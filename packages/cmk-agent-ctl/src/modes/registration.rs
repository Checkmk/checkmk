// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

use crate::certs::trusted_cas;
use crate::{
    agent_receiver_api::{self, RegistrationStatusV2},
    certs, config, misc, site_spec, types, version,
};
use anyhow::{bail, Context, Result as AnyhowResult};
use log::{error, info};
use std::path::Path;

trait TrustEstablishing {
    /// Fetches the certificate of the agent receiver and shows it.
    ///
    /// # Returns
    ///
    /// The PEM-encoded certificate.
    fn fetch_server_certificate(
        &self,
        server: &str,
        port: &u16,
        use_proxy: bool,
    ) -> AnyhowResult<String>;
    fn confirm_server_certificate(&self, server: &str, port: &u16) -> AnyhowResult<()>;
    fn prompt_password(&self, user: &str) -> AnyhowResult<String>;
}

struct InteractiveTrust {}

impl InteractiveTrust {
    fn display_cert(server: &str, port: &u16, use_proxy: bool) -> AnyhowResult<String> {
        let pem_str = certs::fetch_server_cert_pem(server, port, use_proxy)?;
        let pem = certs::parse_pem(&pem_str)?;
        let x509 = pem.parse_x509()?;
        let validity = x509.validity();

        eprintln!("PEM-encoded certificate:\n{pem_str}");
        eprintln!(
            "Issued by:\n\t{}",
            certs::common_names(x509.issuer())?.join(", ")
        );
        eprintln!(
            "Issued to:\n\t{}",
            certs::common_names(x509.subject())?.join(", ")
        );
        eprintln!(
            "Validity:\n\tFrom {}\n\tTo   {}",
            certs::render_asn1_time(&validity.not_before),
            certs::render_asn1_time(&validity.not_after),
        );
        Ok(pem_str)
    }
}

impl TrustEstablishing for InteractiveTrust {
    fn fetch_server_certificate(
        &self,
        server: &str,
        port: &u16,
        use_proxy: bool,
    ) -> AnyhowResult<String> {
        eprintln!("Attempting to register at {server}, port {port}. Server certificate details:\n",);
        InteractiveTrust::display_cert(server, port, use_proxy)
    }

    fn confirm_server_certificate(&self, server: &str, port: &u16) -> AnyhowResult<()> {
        eprintln!();
        eprintln!("Do you want to establish this connection? [Y/n]");
        eprint!("> ");
        loop {
            let mut answer = String::new();
            std::io::stdin()
                .read_line(&mut answer)
                .context("Failed to read answer from standard input")?;
            match answer.to_lowercase().trim() {
                "y" | "" => return Ok(()),
                "n" => {
                    bail!(format!(
                        "Cannot continue without trusting {server}, port {port}"
                    ))
                }
                _ => {
                    eprintln!("Please answer 'y' or 'n'");
                    eprint!("> ");
                }
            }
        }
    }

    fn prompt_password(&self, user: &str) -> AnyhowResult<String> {
        eprintln!();
        eprint!("Password for Checkmk user '{user}':\n> ");
        rpassword::read_password().context("Failed to obtain API password")
    }
}

fn server_trust(
    config: &config::RegistrationConnectionConfig,
    trust_establisher: &impl TrustEstablishing,
) -> AnyhowResult<certs::ServerTrust> {
    if config.root_certificates.is_empty() {
        let server = &config.site_id.server;
        let port = &config.receiver_port;
        let cert = trust_establisher.fetch_server_certificate(
            server,
            port,
            config.client_config.use_proxy,
        )?;
        certs::check_valid_now(&cert)
            .context(format!("Cannot register at {server}, port {port}"))?;
        if !config.trust_server_cert {
            trust_establisher.confirm_server_certificate(server, port)?;
        }
        return Ok(certs::ServerTrust::Confirmed(cert));
    }
    if config.trust_server_cert {
        eprintln!(
            "--trust-cert is set, but root certificates were given in the configuration \
             and will be used to verify the server certificate."
        );
    }
    Ok(certs::ServerTrust::Roots(config.root_certificates.clone()))
}

struct RegistrationInput {
    trust: certs::ServerTrust,
    credentials: types::Credentials,
    uuid: uuid::Uuid,
    private_key: String,
    csr: String,
}

fn prepare_registration(
    config: &config::RegistrationConnectionConfig,
    trust_establisher: &impl TrustEstablishing,
) -> AnyhowResult<RegistrationInput> {
    let uuid = uuid::Uuid::new_v4();
    let (csr, private_key) = certs::make_csr(&uuid.to_string()).context("Error creating CSR.")?;
    let trust = server_trust(config, trust_establisher)?;
    let credentials = if let Some(token) = &config.one_time_token {
        types::Credentials::one_time_token(token.clone())
    } else {
        let username = config
            .username
            .as_ref()
            .context("Username missing while no one-time token provided")?
            .clone();
        let password = if let Some(password) = &config.password {
            password.clone()
        } else {
            trust_establisher.prompt_password(&username)?
        };
        types::Credentials::username_password(username, password)
    };
    Ok(RegistrationInput {
        trust,
        credentials,
        uuid,
        private_key,
        csr,
    })
}

struct RegistrationResult {
    root_cert: String,
    agent_cert: String,
    connection_mode: config::ConnectionMode,
    agent_update_authorization: agent_receiver_api::AgentUpdateAuthorization,
}

impl std::convert::From<agent_receiver_api::RegisterExistingResponse> for RegistrationResult {
    fn from(register_existing_response: agent_receiver_api::RegisterExistingResponse) -> Self {
        Self {
            root_cert: register_existing_response.root_cert,
            agent_cert: register_existing_response.agent_cert,
            connection_mode: register_existing_response.connection_mode,
            agent_update_authorization: register_existing_response.agent_update_authorization,
        }
    }
}

trait RegistrationEndpointCall {
    fn call(
        &self,
        site_url: &reqwest::Url,
        registration_input: &RegistrationInput,
        agent_rec_api: &impl agent_receiver_api::Registration,
    ) -> AnyhowResult<RegistrationResult>;
}

struct RegistrationCallExisting<'a> {
    host_name: &'a str,
}

impl RegistrationEndpointCall for RegistrationCallExisting<'_> {
    fn call(
        &self,
        site_url: &reqwest::Url,
        registration_input: &RegistrationInput,
        agent_rec_api: &impl agent_receiver_api::Registration,
    ) -> AnyhowResult<RegistrationResult> {
        let response = agent_rec_api
            .register_existing(
                site_url,
                &registration_input.trust,
                &registration_input.credentials,
                &registration_input.uuid,
                &registration_input.csr,
                self.host_name,
            )
            .context(format!("Error registering existing host at {}", site_url))?;
        check_root_cert(&response.root_cert, site_url)?;
        Ok(RegistrationResult::from(response))
    }
}

fn check_root_cert(root_cert: &str, site_url: &reqwest::Url) -> AnyhowResult<()> {
    certs::check_valid_now(root_cert)
        .context(format!("The root certificate from {site_url} is not valid"))
}

struct RegistrationCallNew<'a> {
    agent_labels: &'a types::AgentLabels,
}

impl RegistrationEndpointCall for RegistrationCallNew<'_> {
    fn call(
        &self,
        site_url: &reqwest::Url,
        registration_input: &RegistrationInput,
        agent_rec_api: &impl agent_receiver_api::Registration,
    ) -> AnyhowResult<RegistrationResult> {
        let reg_new_response = agent_rec_api
            .register_new(
                site_url,
                &registration_input.trust,
                &registration_input.credentials,
                &registration_input.uuid,
                &registration_input.csr,
                self.agent_labels,
            )
            .context(format!("Error registering new host at {}", site_url))?;
        check_root_cert(&reg_new_response.root_cert, site_url)?;

        loop {
            match agent_rec_api
                .register_new_ongoing(
                    site_url,
                    &reg_new_response.root_cert,
                    &registration_input.credentials,
                    &registration_input.uuid,
                )
                .context(format!(
                    "Error querying registration progress at {}",
                    site_url
                ))? {
                agent_receiver_api::RegisterNewOngoingResponse::InProgress => {
                    println!(
                        "Waiting for registration to complete on Checkmk instance, sleeping 20 s"
                    );
                    std::thread::sleep(std::time::Duration::from_secs(20));
                }
                agent_receiver_api::RegisterNewOngoingResponse::Declined(declined_resp) => bail!(
                    "Registration declined by Checkmk instance: {}",
                    declined_resp.reason
                ),
                agent_receiver_api::RegisterNewOngoingResponse::Success(success_resp) => {
                    return Ok(RegistrationResult {
                        root_cert: reg_new_response.root_cert,
                        agent_cert: success_resp.agent_cert,
                        connection_mode: success_resp.connection_mode,
                        agent_update_authorization: success_resp.agent_update_authorization,
                    });
                }
            }
        }
    }
}

fn direct_registration(
    config: &config::RegistrationConnectionConfig,
    registration_input: &RegistrationInput,
    registry: &mut config::WritableRegistry,
    agent_rec_api: &impl agent_receiver_api::Registration,
    endpoint_call: &impl RegistrationEndpointCall,
) -> AnyhowResult<AddedConnection> {
    let registration_result = endpoint_call.call(
        &site_spec::make_site_url(&config.site_id, &config.receiver_port)?,
        registration_input,
        agent_rec_api,
    )?;

    let mut root_certs = vec![registration_result.root_cert];
    config::add_missing_root_certs(&mut root_certs, &config.root_certificates);

    registry.register_connection(
        &registration_result.connection_mode,
        &config.site_id,
        config::TrustedConnectionWithRemote {
            trust: config::TrustedConnection {
                uuid: registration_input.uuid,
                private_key: registration_input.private_key.clone(),
                certificate: registration_result.agent_cert,
                root_certs,
            },
            receiver_port: config.receiver_port,
            agent_update_authorization: registration_result.agent_update_authorization,
        },
    );

    registry.save()?;

    Ok(AddedConnection {
        uuid: registration_input.uuid,
        credentials: registration_input.credentials.clone(),
        agent_update_authorization: registration_result.agent_update_authorization,
    })
}

fn proxy_registration(
    config: &config::RegisterExistingConfig,
    agent_rec_api: &impl agent_receiver_api::Registration,
    trust_establisher: &impl TrustEstablishing,
) -> AnyhowResult<()> {
    let registration_input = prepare_registration(&config.connection_config, trust_establisher)?;

    let registration_result = RegistrationCallExisting {
        host_name: &config.host_name,
    }
    .call(
        &site_spec::make_site_url(
            &config.connection_config.site_id,
            &config.connection_config.receiver_port,
        )?,
        &registration_input,
        agent_rec_api,
    )?;

    if registration_result.connection_mode == config::ConnectionMode::Push {
        eprintln!(
            "WARNING: The host you just registered is configured to be a push host. The imported \
             connection will only work if the monitored host can connect to the monitoring server."
        )
    }

    println!(
        "{}",
        serde_json::to_string(&ProxyPullData {
            agent_controller_version: String::from(version::VERSION),
            connection: config::TrustedConnection {
                uuid: registration_input.uuid,
                private_key: registration_input.private_key,
                certificate: registration_result.agent_cert,
                root_certs: vec![registration_result.root_cert],
            }
        })?
    );
    Ok(())
}

#[derive(serde::Serialize, serde::Deserialize)]
pub struct ProxyPullData {
    pub agent_controller_version: String,
    pub connection: config::TrustedConnection,
}

impl config::JSONLoader for ProxyPullData {}

/// A connection that a registration added to the registry.
pub struct AddedConnection {
    pub uuid: uuid::Uuid,
    /// The credentials the registration used, including a password typed at the
    /// prompt.
    // TODO(au): Read the credentials before the registration starts. They only
    // pass through here because the password prompt happens in the middle of the
    // registration.
    pub credentials: types::Credentials,
    pub agent_update_authorization: agent_receiver_api::AgentUpdateAuthorization,
}

#[cfg(test)]
impl AddedConnection {
    /// With placeholder credentials.
    pub fn new(
        uuid: uuid::Uuid,
        agent_update_authorization: agent_receiver_api::AgentUpdateAuthorization,
    ) -> Self {
        Self {
            uuid,
            credentials: types::Credentials::username_password("user", "password"),
            agent_update_authorization,
        }
    }
}

pub fn register_existing(
    config: &config::RegisterExistingConfig,
    registry_path: &Path,
) -> AnyhowResult<AddedConnection> {
    let registration_input = prepare_registration(&config.connection_config, &InteractiveTrust {})?;
    let connection = direct_registration(
        &config.connection_config,
        &registration_input,
        &mut config::Registry::writable(registry_path)?,
        &agent_receiver_api::Api {
            use_proxy: config.connection_config.client_config.use_proxy,
        },
        &RegistrationCallExisting {
            host_name: &config.host_name,
        },
    )?;
    println!("Registration complete.");
    Ok(connection)
}

pub fn register_new(
    config: &config::RegisterNewConfig,
    registry_path: &Path,
) -> AnyhowResult<AddedConnection> {
    let registration_input = prepare_registration(&config.connection_config, &InteractiveTrust {})?;
    register_new_prepared(
        config,
        &registration_input,
        &mut config::Registry::writable(registry_path)?,
    )
}

fn register_new_prepared(
    config: &config::RegisterNewConfig,
    registration_input: &RegistrationInput,
    registry: &mut config::WritableRegistry,
) -> AnyhowResult<AddedConnection> {
    let connection = direct_registration(
        &config.connection_config,
        registration_input,
        registry,
        &agent_receiver_api::Api {
            use_proxy: config.connection_config.client_config.use_proxy,
        },
        &RegistrationCallNew {
            agent_labels: &config.agent_labels,
        },
    )?;
    println!(
        "Registration complete. It may take few minutes until the newly created host and its services are visible in the site."
    );
    Ok(connection)
}

/// Register the pre-configured connections that are not registered yet.
///
/// # Returns
///
/// The connections that were added.
pub fn register_pre_configured(
    pre_configured_connections: &config::PreConfiguredConnections,
    client_config: &config::ClientConfig,
    registry: &mut config::WritableRegistry,
    baked_cas: &trusted_cas::BakedCAs,
) -> AnyhowResult<Vec<AddedConnection>> {
    _register_pre_configured(
        pre_configured_connections,
        client_config,
        registry,
        &RegistrationPreConfiguredImpl {},
        baked_cas,
    )
}

fn _register_pre_configured(
    pre_configured_connections: &config::PreConfiguredConnections,
    client_config: &config::ClientConfig,
    registry: &mut config::WritableRegistry,
    registration_pre_configured: &impl RegistrationPreConfigured,
    baked_cas: &trusted_cas::BakedCAs,
) -> AnyhowResult<Vec<AddedConnection>> {
    let context = PreConfiguredContext {
        agent_labels: &pre_configured_connections.agent_labels,
        client_config,
        baked_cas,
    };
    // Keep and overwrite let the order decide which connection becomes the update
    // source, and which one the Python updater is registered for. A HashMap
    // iterates differently at every start.
    let mut connections: Vec<_> = pre_configured_connections.connections.iter().collect();
    connections.sort_by_key(|(site_id, _)| *site_id);
    let mut added_connections = vec![];
    for (site_id, pre_configured_connection) in connections {
        match process_pre_configured_connection(
            site_id,
            pre_configured_connection,
            &context,
            registry,
            registration_pre_configured,
        ) {
            Ok(Some(connection)) => added_connections.push(connection),
            Ok(None) => {}
            Err(error) => error!(
                "Error while processing connection {}: {}",
                site_id,
                misc::anyhow_error_to_human_readable(&error)
            ),
        }
    }

    if !pre_configured_connections.keep_existing_connections {
        delete_vanished_connections(
            registry,
            registry
                .get_registered_site_ids()
                .filter(|site_id| !pre_configured_connections.connections.contains_key(site_id))
                .cloned()
                .collect::<Vec<site_spec::SiteID>>()
                .iter(),
        )
    }

    registry
        .save()
        .context("Failed to save registered connections")?;
    Ok(added_connections)
}

trait RegistrationPreConfigured {
    fn register(
        &self,
        config: &config::RegisterNewConfig,
        registry: &mut config::WritableRegistry,
    ) -> AnyhowResult<AddedConnection>;

    fn registration_status_v2(
        &self,
        site_id: &site_spec::SiteID,
        connection: &config::TrustedConnectionWithRemote,
        client_config: &config::ClientConfig,
    ) -> AnyhowResult<agent_receiver_api::RegistrationStatusV2Response>;
}

struct RegistrationPreConfiguredImpl;

impl RegistrationPreConfigured for RegistrationPreConfiguredImpl {
    fn register(
        &self,
        config: &config::RegisterNewConfig,
        registry: &mut config::WritableRegistry,
    ) -> AnyhowResult<AddedConnection> {
        register_new_prepared(
            config,
            &prepare_registration(&config.connection_config, &InteractiveTrust {})?,
            registry,
        )
    }

    fn registration_status_v2(
        &self,
        site_id: &site_spec::SiteID,
        connection: &config::TrustedConnectionWithRemote,
        client_config: &config::ClientConfig,
    ) -> AnyhowResult<agent_receiver_api::RegistrationStatusV2Response> {
        agent_receiver_api::Api {
            use_proxy: client_config.use_proxy,
        }
        .registration_status_v2(
            &site_spec::make_site_url(site_id, &connection.receiver_port)?,
            &connection.trust,
        )
    }
}

/// The inputs of [`_register_pre_configured`] that are the same for every connection.
struct PreConfiguredContext<'a> {
    agent_labels: &'a types::AgentLabels,
    client_config: &'a config::ClientConfig,
    baked_cas: &'a trusted_cas::BakedCAs,
}

fn process_pre_configured_connection(
    site_id: &site_spec::SiteID,
    pre_configured: &config::PreConfiguredConnection,
    context: &PreConfiguredContext,
    registry: &mut config::WritableRegistry,
    registration_pre_configured: &impl RegistrationPreConfigured,
) -> AnyhowResult<Option<AddedConnection>> {
    let client_config = context.client_config;
    let receiver_port = match pre_configured.port {
        Some(receiver_port) => receiver_port,
        None => site_spec::discover_receiver_port(site_id, client_config)?,
    };

    if let Some(registered_connection) = registry.get_connection_as_mut(site_id) {
        registered_connection.receiver_port = receiver_port;
        info!(
            "Updated agent receiver port for existing connection {}",
            site_id
        );
        if matches!(
            registration_pre_configured.registration_status_v2(
                site_id,
                registered_connection,
                client_config
            )?,
            agent_receiver_api::RegistrationStatusV2Response::Registered(..)
        ) {
            return Ok(None);
        }
    }

    let (username, password, one_time_token) = match &pre_configured.credentials {
        types::Credentials::UsernamePassword { username, password } => {
            (Some(username.clone()), Some(password.clone()), None)
        }
        types::Credentials::OneTimeToken { ott } => (None, None, Some(ott.clone())),
    };

    // The baked CAs are trusted for the registration handshake as well, so that a host can
    // still register while the site is presenting a certificate of an upcoming CA.
    let mut root_certificates = vec![pre_configured.root_cert.clone()];
    if let Some(site_cas) = context.baked_cas.get(&site_id.site) {
        config::add_missing_root_certs(&mut root_certificates, site_cas);
    }

    let registration_config = config::RegisterNewConfig::new(
        config::RegistrationConnectionConfig {
            site_id: site_id.clone(),
            receiver_port,
            username: username.clone(),
            password: password.clone(),
            one_time_token,
            root_certificates,
            trust_server_cert: false,
            client_config: client_config.clone(),
        },
        context.agent_labels.clone(),
    )?;

    let connection = registration_pre_configured.register(&registration_config, registry)?;
    info!("Registered new connection {}", site_id);

    Ok(Some(connection))
}

fn delete_vanished_connections<'a>(
    registry: &mut config::WritableRegistry,
    site_ids_to_delete: impl Iterator<Item = &'a site_spec::SiteID>,
) {
    for site_id in site_ids_to_delete {
        if let Err(error) = registry.delete_standard_connection(site_id) {
            error!(
                "Error deleting vanished connection {}: {}",
                site_id,
                misc::anyhow_error_to_human_readable(&error)
            )
        }
    }

    registry.clear_imported();
}

pub fn proxy_register(config: &config::RegisterExistingConfig) -> AnyhowResult<()> {
    proxy_registration(
        config,
        &agent_receiver_api::Api {
            use_proxy: config.connection_config.client_config.use_proxy,
        },
        &InteractiveTrust {},
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use config::test_helpers::TestRegistry;
    use std::str::FromStr;

    const SERVER: &str = "server";
    const PORT: u16 = 8000;
    const SITE: &str = "site";
    const HOST_NAME: &str = "host";
    const USERNAME: &str = "user";
    const SERVER_CERT: &str = crate::constants::TEST_CERT_OK;

    fn site_id() -> site_spec::SiteID {
        site_spec::SiteID {
            server: String::from(SERVER),
            site: String::from(SITE),
        }
    }

    fn expected_url() -> reqwest::Url {
        site_spec::make_site_url(&site_id(), &PORT).unwrap()
    }

    enum RegistrationMethod {
        Existing,
        New,
    }

    struct MockApi {
        root_cert: String,
        expected_trust: certs::ServerTrust,
        expected_registration_method: Option<RegistrationMethod>,
        agent_update_authorization: agent_receiver_api::AgentUpdateAuthorization,
    }

    impl agent_receiver_api::Registration for MockApi {
        fn register_existing(
            &self,
            base_url: &reqwest::Url,
            trust: &certs::ServerTrust,
            _credentials: &types::Credentials,
            _uuid: &uuid::Uuid,
            _csr: &str,
            host_name: &str,
        ) -> AnyhowResult<agent_receiver_api::RegisterExistingResponse> {
            assert!(matches!(
                self.expected_registration_method.as_ref().unwrap(),
                RegistrationMethod::Existing
            ));
            assert!(base_url == &expected_url());
            assert_eq!(trust, &self.expected_trust);
            assert!(host_name == HOST_NAME);
            Ok(agent_receiver_api::RegisterExistingResponse {
                root_cert: self.root_cert.clone(),
                agent_cert: String::from("agent_cert"),
                connection_mode: config::ConnectionMode::Pull,
                agent_update_authorization: self.agent_update_authorization,
            })
        }

        fn register_new(
            &self,
            base_url: &reqwest::Url,
            trust: &certs::ServerTrust,
            _credentials: &types::Credentials,
            _uuid: &uuid::Uuid,
            _csr: &str,
            ag_labels: &types::AgentLabels,
        ) -> AnyhowResult<agent_receiver_api::RegisterNewResponse> {
            assert!(matches!(
                self.expected_registration_method.as_ref().unwrap(),
                RegistrationMethod::New
            ));
            assert!(base_url == &expected_url());
            assert_eq!(trust, &self.expected_trust);
            assert!(ag_labels == &agent_labels());
            Ok(agent_receiver_api::RegisterNewResponse {
                root_cert: self.root_cert.clone(),
            })
        }

        fn register_new_ongoing(
            &self,
            base_url: &reqwest::Url,
            _root_cert: &str,
            _credentials: &types::Credentials,
            _uuid: &uuid::Uuid,
        ) -> AnyhowResult<agent_receiver_api::RegisterNewOngoingResponse> {
            assert!(matches!(
                self.expected_registration_method.as_ref().unwrap(),
                RegistrationMethod::New
            ));
            assert!(base_url == &expected_url());
            Ok(agent_receiver_api::RegisterNewOngoingResponse::Success(
                agent_receiver_api::RegisterNewOngoingResponseSuccess {
                    agent_cert: String::from("agent_cert"),
                    connection_mode: config::ConnectionMode::Push,
                    agent_update_authorization: self.agent_update_authorization,
                },
            ))
        }
    }

    struct MockInteractiveTrust {
        expect_server_cert_fetch: bool,
        expect_server_cert_question: bool,
        expect_password_prompt: bool,
    }

    impl TrustEstablishing for MockInteractiveTrust {
        fn fetch_server_certificate(
            &self,
            server: &str,
            port: &u16,
            _use_proxy: bool,
        ) -> AnyhowResult<String> {
            assert!(self.expect_server_cert_fetch);
            assert!(server == SERVER);
            assert!(port == &PORT);
            Ok(String::from(SERVER_CERT))
        }

        fn confirm_server_certificate(&self, server: &str, port: &u16) -> AnyhowResult<()> {
            assert!(self.expect_server_cert_question);
            assert!(server == SERVER);
            assert!(port == &PORT);
            Ok(())
        }

        fn prompt_password(&self, user: &str) -> AnyhowResult<String> {
            assert!(self.expect_password_prompt);
            assert_eq!(user, USERNAME);
            Ok(String::from("password"))
        }
    }

    fn expired_cert() -> String {
        let mut params = rcgen::CertificateParams::new(vec![String::from(SERVER)]).unwrap();
        params.not_before = rcgen::date_time_ymd(2000, 1, 1);
        params.not_after = rcgen::date_time_ymd(2001, 1, 1);
        let cert = params
            .self_signed(&rcgen::KeyPair::generate().unwrap())
            .unwrap();
        pem_rfc7468::encode_string("CERTIFICATE", pem_rfc7468::LineEnding::LF, cert.der()).unwrap()
    }

    /// Fetches `server_cert` and declines it when asked.
    struct DecliningTrust {
        server_cert: String,
    }

    impl TrustEstablishing for DecliningTrust {
        fn fetch_server_certificate(
            &self,
            _server: &str,
            _port: &u16,
            _use_proxy: bool,
        ) -> AnyhowResult<String> {
            Ok(self.server_cert.clone())
        }

        fn confirm_server_certificate(&self, _server: &str, _port: &u16) -> AnyhowResult<()> {
            bail!("declined")
        }

        fn prompt_password(&self, _user: &str) -> AnyhowResult<String> {
            Ok(String::from("password"))
        }
    }

    fn agent_labels() -> types::AgentLabels {
        let mut al = std::collections::HashMap::new();
        al.insert(String::from("a"), String::from("b"));
        al
    }

    fn registration_connection_config(
        root_certificates: Vec<String>,
        password: Option<String>,
        trust_server_cert: bool,
    ) -> config::RegistrationConnectionConfig {
        config::RegistrationConnectionConfig {
            site_id: site_id(),
            receiver_port: PORT,
            username: Some(String::from(USERNAME)),
            password,
            one_time_token: None,
            root_certificates,
            trust_server_cert,
            client_config: config::ClientConfig {
                use_proxy: false,
                validate_api_cert: false,
            },
        }
    }

    mod test_prepare_registration {
        use super::*;

        #[test]
        fn test_interactive_trust() {
            assert_eq!(
                prepare_registration(
                    &registration_connection_config(vec![], None, false),
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: true,
                        expect_server_cert_question: true,
                        expect_password_prompt: true,
                    },
                )
                .unwrap()
                .trust,
                certs::ServerTrust::Confirmed(String::from(SERVER_CERT))
            );
        }

        /// CMK-38212
        #[test]
        fn test_trust_server_cert_skips_only_the_question() {
            assert_eq!(
                prepare_registration(
                    &registration_connection_config(vec![], Some(String::from("password")), true),
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: true,
                        expect_server_cert_question: false,
                        expect_password_prompt: false,
                    },
                )
                .unwrap()
                .trust,
                certs::ServerTrust::Confirmed(String::from(SERVER_CERT))
            );
        }

        /// CMK-38212
        #[test]
        fn test_a_declined_server_cert_stops_the_registration() {
            assert!(format!(
                "{:#}",
                prepare_registration(
                    &registration_connection_config(vec![], None, false),
                    &DecliningTrust {
                        server_cert: String::from(SERVER_CERT),
                    },
                )
                .err()
                .unwrap()
            )
            .contains("declined"));
        }

        /// CMK-38212
        #[test]
        fn test_an_expired_server_cert_stops_the_registration_before_the_question() {
            assert!(format!(
                "{:#}",
                prepare_registration(
                    &registration_connection_config(vec![], None, false),
                    &DecliningTrust {
                        server_cert: expired_cert(),
                    },
                )
                .err()
                .unwrap()
            )
            .contains("The certificate expired on"));
        }

        #[test]
        fn test_prepare_registration_with_token() {
            let mut config = registration_connection_config(
                vec![],
                None,
                true, /* no question about the server certificate */
            );
            config.username = None;
            config.one_time_token = Some(String::from("ott-token"));

            let registration = prepare_registration(
                &config,
                &MockInteractiveTrust {
                    expect_server_cert_fetch: true,
                    expect_server_cert_question: false,
                    expect_password_prompt: false,
                },
            )
            .expect("token-based registration should succeed");

            match registration.credentials {
                types::Credentials::OneTimeToken { ref ott } => {
                    assert_eq!(ott, "ott-token");
                }
                _ => panic!("expected one-time-token credentials"),
            }
        }

        #[test]
        fn test_root_cert_from_config() {
            assert!(prepare_registration(
                &registration_connection_config(
                    vec![String::from("root_certificate")],
                    Some(String::from("password")),
                    false
                ),
                &MockInteractiveTrust {
                    expect_server_cert_fetch: false,
                    expect_server_cert_question: false,
                    expect_password_prompt: false,
                },
            )
            .is_ok());
        }

        #[test]
        fn test_root_cert_from_config_and_trust_server_cert() {
            assert!(prepare_registration(
                &registration_connection_config(vec![String::from("root_certificate")], None, true),
                &MockInteractiveTrust {
                    expect_server_cert_fetch: false,
                    expect_server_cert_question: false,
                    expect_password_prompt: true,
                },
            )
            .is_ok());
        }
    }

    mod test_register_manual {
        use super::*;

        /// CMK-39588 AC3
        #[test]
        fn test_a_new_registration_with_the_site_of_the_source_becomes_the_source() {
            use crate::config::JSONLoader;
            use crate::environment::{PathResolver, SetupMode};
            use crate::updater;

            let dir = tempfile::TempDir::new().unwrap();
            let paths = PathResolver::new(SetupMode::Classic, dir.path());
            let r = TestRegistry::new();
            let config = registration_connection_config(vec![], None, false);
            let trust = MockInteractiveTrust {
                expect_server_cert_fetch: true,
                expect_server_cert_question: true,
                expect_password_prompt: true,
            };
            let api = MockApi {
                root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                expected_registration_method: Some(RegistrationMethod::Existing),
                agent_update_authorization:
                    agent_receiver_api::AgentUpdateAuthorization::Authorized,
            };
            let call = RegistrationCallExisting {
                host_name: HOST_NAME,
            };
            let register = |registry: &mut config::WritableRegistry| {
                let connection = direct_registration(
                    &config,
                    &prepare_registration(&config, &trust).unwrap(),
                    registry,
                    &api,
                    &call,
                )
                .unwrap();
                let uuid = connection.uuid;
                updater::after_connection_changes(
                    &paths,
                    &[connection],
                    &config::UpdaterRegistration::Keep,
                    None,
                    registry,
                )
                .unwrap();
                uuid
            };

            let mut registry = r.writable();
            register(&mut registry);
            let second = register(&mut registry);

            assert_eq!(
                updater::UpdateState::load(&paths.updater_state_path)
                    .unwrap()
                    .source
                    .unwrap()
                    .uuid,
                second
            );
        }

        /// CMK-39588 AC1
        #[test]
        fn test_register_existing_carries_the_authorization() {
            let registration_config = registration_connection_config(vec![], None, false);

            let connection = direct_registration(
                &registration_config,
                &prepare_registration(
                    &registration_config,
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: true,
                        expect_server_cert_question: true,
                        expect_password_prompt: true,
                    },
                )
                .unwrap(),
                &mut TestRegistry::new().writable(),
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::NotPermitted,
                },
                &RegistrationCallExisting {
                    host_name: HOST_NAME,
                },
            )
            .unwrap();

            assert_eq!(
                connection.agent_update_authorization,
                agent_receiver_api::AgentUpdateAuthorization::NotPermitted
            );
        }

        /// CMK-41723 AC4
        #[test]
        fn test_register_existing_keeps_the_answer_of_the_site_in_the_registry() {
            let registration_config = registration_connection_config(vec![], None, false);
            let r = TestRegistry::new();
            let mut registry = r.writable();

            direct_registration(
                &registration_config,
                &prepare_registration(
                    &registration_config,
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: true,
                        expect_server_cert_question: true,
                        expect_password_prompt: true,
                    },
                )
                .unwrap(),
                &mut registry,
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::CommunityEdition,
                },
                &RegistrationCallExisting {
                    host_name: HOST_NAME,
                },
            )
            .unwrap();

            let (_site_id, connection) = registry.get_standard_pull_connections().next().unwrap();
            assert_eq!(
                connection.agent_update_authorization,
                agent_receiver_api::AgentUpdateAuthorization::CommunityEdition
            );
        }

        /// CMK-39588 AC1, AC6
        #[test]
        fn test_register_new_carries_the_authorization() {
            let registration_config = registration_connection_config(
                vec![String::from("root_certificate")],
                Some(String::from("password")),
                false,
            );

            let connection = direct_registration(
                &registration_config,
                &prepare_registration(
                    &registration_config,
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: false,
                        expect_server_cert_question: false,
                        expect_password_prompt: false,
                    },
                )
                .unwrap(),
                &mut TestRegistry::new().writable(),
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Roots(vec![String::from(
                        "root_certificate",
                    )]),
                    expected_registration_method: Some(RegistrationMethod::New),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::NotPermitted,
                },
                &RegistrationCallNew {
                    agent_labels: &agent_labels(),
                },
            )
            .unwrap();

            assert_eq!(
                connection.agent_update_authorization,
                agent_receiver_api::AgentUpdateAuthorization::NotPermitted
            );
        }

        #[test]
        fn test_existing() {
            let r = TestRegistry::new();
            let registry = &mut r.writable();
            let registration_config = registration_connection_config(vec![], None, false);
            let registration_input = prepare_registration(
                &registration_config,
                &MockInteractiveTrust {
                    expect_server_cert_fetch: true,
                    expect_server_cert_question: true,
                    expect_password_prompt: true,
                },
            )
            .unwrap();
            assert!(!registry.path().exists());
            assert!(direct_registration(
                &registration_config,
                &registration_input,
                registry,
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                },
                &RegistrationCallExisting {
                    host_name: HOST_NAME
                },
            )
            .is_ok());
            assert!(!registry.is_empty());
            assert!(registry.path().exists());
        }

        #[test]
        fn test_new() {
            let r = TestRegistry::new();
            let registry = &mut r.writable();
            let registration_config = registration_connection_config(
                vec![String::from("root_certificate")],
                Some(String::from("password")),
                false,
            );
            let registration_input = prepare_registration(
                &registration_config,
                &MockInteractiveTrust {
                    expect_server_cert_fetch: false,
                    expect_server_cert_question: false,
                    expect_password_prompt: false,
                },
            )
            .unwrap();
            assert!(!registry.path().exists());
            assert!(direct_registration(
                &registration_config,
                &registration_input,
                registry,
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Roots(vec![String::from(
                        "root_certificate"
                    )]),
                    expected_registration_method: Some(RegistrationMethod::New),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                },
                &RegistrationCallNew {
                    agent_labels: &agent_labels()
                },
            )
            .is_ok());
            assert!(!registry.is_empty());
            assert!(registry.path().exists());
        }

        #[test]
        fn test_proxy() {
            assert!(proxy_registration(
                &config::RegisterExistingConfig {
                    connection_config: registration_connection_config(vec![], None, true),
                    host_name: String::from(HOST_NAME),
                },
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                },
                &MockInteractiveTrust {
                    expect_server_cert_fetch: true,
                    expect_server_cert_question: false,
                    expect_password_prompt: true,
                },
            )
            .is_ok());
        }

        /// CMK-38212
        #[test]
        fn test_existing_rejects_expired_root_cert() {
            let r = TestRegistry::new();
            let registration_config = registration_connection_config(vec![], None, false);

            let error = direct_registration(
                &registration_config,
                &prepare_registration(
                    &registration_config,
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: true,
                        expect_server_cert_question: true,
                        expect_password_prompt: true,
                    },
                )
                .unwrap(),
                &mut r.writable(),
                &MockApi {
                    root_cert: expired_cert(),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                },
                &RegistrationCallExisting {
                    host_name: HOST_NAME,
                },
            )
            .err()
            .unwrap();

            assert!(format!("{error:#}").contains("is not valid: The certificate expired on"));
            assert!(!r.registry.path().exists());
        }

        /// CMK-38212
        #[test]
        fn test_new_rejects_expired_root_cert() {
            let r = TestRegistry::new();
            let registration_config = registration_connection_config(
                vec![String::from("root_certificate")],
                Some(String::from("password")),
                false,
            );

            let error = direct_registration(
                &registration_config,
                &prepare_registration(
                    &registration_config,
                    &MockInteractiveTrust {
                        expect_server_cert_fetch: false,
                        expect_server_cert_question: false,
                        expect_password_prompt: false,
                    },
                )
                .unwrap(),
                &mut r.writable(),
                &MockApi {
                    root_cert: expired_cert(),
                    expected_trust: certs::ServerTrust::Roots(vec![String::from(
                        "root_certificate",
                    )]),
                    expected_registration_method: Some(RegistrationMethod::New),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                },
                &RegistrationCallNew {
                    agent_labels: &agent_labels(),
                },
            )
            .err()
            .unwrap();

            assert!(format!("{error:#}").contains("is not valid: The certificate expired on"));
            assert!(!r.registry.path().exists());
        }
    }

    mod test_register_pre_configured {
        use super::*;

        fn registry() -> TestRegistry {
            TestRegistry::new()
                .add_connection(
                    &config::ConnectionMode::Pull,
                    "server/pre-baked-pull-site",
                    uuid::Uuid::new_v4(),
                )
                .add_connection(
                    &config::ConnectionMode::Pull,
                    "server/other-pull-site",
                    uuid::Uuid::new_v4(),
                )
                .add_connection(
                    &config::ConnectionMode::Push,
                    "server/pre-baked-push-site",
                    uuid::Uuid::new_v4(),
                )
                .add_connection(
                    &config::ConnectionMode::Push,
                    "server/other-push-site",
                    uuid::Uuid::new_v4(),
                )
                .add_imported_connection(uuid::Uuid::new_v4())
        }

        fn pre_configured_connections(
            keep_existing_connections: bool,
        ) -> config::PreConfiguredConnections {
            config::PreConfiguredConnections {
                connections: std::collections::HashMap::from([
                    (
                        site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap(),
                        config::PreConfiguredConnection {
                            port: Some(1001),
                            credentials: types::Credentials::username_password("user", "password"),
                            root_cert: String::from("root_cert"),
                        },
                    ),
                    (
                        site_spec::SiteID::from_str("server/pre-baked-pull-site-2").unwrap(),
                        config::PreConfiguredConnection {
                            port: Some(1002),
                            credentials: types::Credentials::username_password("user", "password"),
                            root_cert: String::from("root_cert"),
                        },
                    ),
                    (
                        site_spec::SiteID::from_str("server/pre-baked-push-site").unwrap(),
                        config::PreConfiguredConnection {
                            port: Some(1003),
                            credentials: types::Credentials::username_password("user", "password"),
                            root_cert: String::from("root_cert"),
                        },
                    ),
                    (
                        site_spec::SiteID::from_str("server/pre-baked-push-site-2").unwrap(),
                        config::PreConfiguredConnection {
                            port: Some(1004),
                            credentials: types::Credentials::username_password("user", "password"),
                            root_cert: String::from("root_cert"),
                        },
                    ),
                ]),
                agent_labels: types::AgentLabels::from([(
                    String::from("key"),
                    String::from("value"),
                )]),
                keep_existing_connections,
            }
        }

        struct MockRegistrationPreConfiguredImpl {
            is_registered_at_remote: bool,
            expected_root_certificates: Vec<String>,
        }

        impl RegistrationPreConfigured for MockRegistrationPreConfiguredImpl {
            fn register(
                &self,
                config: &config::RegisterNewConfig,
                registry: &mut config::WritableRegistry,
            ) -> AnyhowResult<AddedConnection> {
                assert!(config.connection_config.password.is_some());
                assert_eq!(
                    config.connection_config.root_certificates,
                    self.expected_root_certificates
                );
                assert!(!config.connection_config.trust_server_cert);
                assert_eq!(config.agent_labels.get("key").unwrap(), "value");
                let uuid = uuid::Uuid::new_v4();
                registry.register_connection(
                    std::collections::HashMap::from([
                        ("server/pre-baked-pull-site", config::ConnectionMode::Pull),
                        ("server/pre-baked-pull-site-2", config::ConnectionMode::Pull),
                        ("server/pre-baked-push-site", config::ConnectionMode::Push),
                        ("server/pre-baked-push-site-2", config::ConnectionMode::Push),
                    ])
                    .get(config.connection_config.site_id.to_string().as_str())
                    .unwrap(),
                    &config.connection_config.site_id,
                    config::TrustedConnectionWithRemote {
                        trust: config::TrustedConnection {
                            uuid,
                            private_key: String::from("private_key"),
                            certificate: String::from("certificate"),
                            root_certs: vec![String::from("root_cert")],
                        },
                        receiver_port: config.connection_config.receiver_port,
                        agent_update_authorization: Default::default(),
                    },
                );
                Ok(AddedConnection {
                    uuid,
                    credentials: types::Credentials::username_password("user", "password"),
                    agent_update_authorization:
                        agent_receiver_api::AgentUpdateAuthorization::Authorized,
                })
            }

            fn registration_status_v2(
                &self,
                _site_id: &site_spec::SiteID,
                _connection: &config::TrustedConnectionWithRemote,
                _client_config: &config::ClientConfig,
            ) -> AnyhowResult<agent_receiver_api::RegistrationStatusV2Response> {
                Ok(if self.is_registered_at_remote {
                    agent_receiver_api::RegistrationStatusV2Response::Registered(
                        agent_receiver_api::RegistrationStatusV2ResponseRegistered {
                            hostname: String::from("my-host"),
                            connection_mode: config::ConnectionMode::Pull,
                        },
                    )
                } else {
                    agent_receiver_api::RegistrationStatusV2Response::NotRegistered
                })
            }
        }

        fn test_registered_standard_connections<'a>(
            expected_site_ids: impl Iterator<Item = &'a str>,
            registered_connections: impl Iterator<
                Item = (
                    &'a site_spec::SiteID,
                    &'a config::TrustedConnectionWithRemote,
                ),
            >,
        ) {
            let mut exp_site_ids: Vec<&str> = expected_site_ids.collect();
            exp_site_ids.sort_unstable();
            let mut reg_site_ids: Vec<String> = registered_connections
                .map(|site_id_and_conn| site_id_and_conn.0.to_string())
                .collect();
            reg_site_ids.sort_unstable();
            assert_eq!(exp_site_ids, reg_site_ids);
        }

        fn test_registry_after_registration(
            keep_existing_connections: bool,
            registry: &config::Registry,
        ) {
            // We reload to ensure that the changes were written to disk
            let registry = config::Registry::from_file(registry.path()).unwrap();

            let mut expected_pull_site_ids =
                vec!["server/pre-baked-pull-site", "server/pre-baked-pull-site-2"];
            let mut expected_push_site_ids =
                vec!["server/pre-baked-push-site", "server/pre-baked-push-site-2"];
            if keep_existing_connections {
                expected_pull_site_ids.push("server/other-pull-site");
                expected_push_site_ids.push("server/other-push-site");
            }
            test_registered_standard_connections(
                expected_pull_site_ids.into_iter(),
                registry.get_standard_pull_connections(),
            );
            test_registered_standard_connections(
                expected_push_site_ids.into_iter(),
                registry.get_push_connections(),
            );

            assert_eq!(
                registry
                    .get_connection(
                        &site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap()
                    )
                    .unwrap()
                    .receiver_port,
                1001
            );
            assert_eq!(
                registry
                    .get_connection(
                        &site_spec::SiteID::from_str("server/pre-baked-push-site").unwrap()
                    )
                    .unwrap()
                    .receiver_port,
                1003
            );

            assert_eq!(
                registry.get_imported_pull_connections().count(),
                match keep_existing_connections {
                    true => 1,
                    false => 0,
                },
            );
        }

        #[test]
        fn test_keep_existing_connections() {
            let r = registry();
            let mut writable = r.writable();
            assert!(_register_pre_configured(
                &pre_configured_connections(true),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .is_ok());
            test_registry_after_registration(true, &writable)
        }

        #[test]
        fn test_only_the_added_connections_are_returned() {
            let r = registry();
            let mut writable = r.writable();
            let added_connections = _register_pre_configured(
                &pre_configured_connections(true),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .unwrap();
            let mut site_ids: Vec<String> = added_connections
                .iter()
                .map(|connection| {
                    writable
                        .retrieve_standard_connection_by_uuid(&connection.uuid)
                        .unwrap()
                        .to_string()
                })
                .collect();
            site_ids.sort();
            assert_eq!(
                site_ids,
                [
                    "server/pre-baked-pull-site-2",
                    "server/pre-baked-push-site-2"
                ]
            );
        }

        /// CMK-39588 AC6
        #[test]
        fn test_registrations_are_sorted_by_site_id() {
            let r = registry();
            let mut writable = r.writable();
            let added_connections = _register_pre_configured(
                &pre_configured_connections(true),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: false,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .unwrap();
            let site_ids: Vec<String> = added_connections
                .iter()
                .map(|connection| {
                    writable
                        .retrieve_standard_connection_by_uuid(&connection.uuid)
                        .unwrap()
                        .to_string()
                })
                .collect();
            assert_eq!(
                site_ids,
                [
                    "server/pre-baked-pull-site",
                    "server/pre-baked-pull-site-2",
                    "server/pre-baked-push-site",
                    "server/pre-baked-push-site-2",
                ]
            );
        }

        #[test]
        fn test_remove_vanished_connections() {
            let r = registry();
            let mut writable = r.writable();
            assert!(_register_pre_configured(
                &pre_configured_connections(false),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .is_ok());
            test_registry_after_registration(false, &writable)
        }

        #[test]
        fn test_port_update_only() {
            let r = TestRegistry::new().add_connection(
                &config::ConnectionMode::Pull,
                "server/pre-baked-pull-site",
                uuid::Uuid::new_v4(),
            );
            let pre_configured_connections = config::PreConfiguredConnections {
                connections: std::collections::HashMap::from([(
                    site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap(),
                    config::PreConfiguredConnection {
                        port: Some(1001),
                        credentials: types::Credentials::username_password("user", "password"),
                        root_cert: String::from("root_cert"),
                    },
                )]),
                agent_labels: types::AgentLabels::from([(
                    String::from("key"),
                    String::from("value"),
                )]),
                keep_existing_connections: true,
            };
            let registry = &mut r.writable();
            assert!(_register_pre_configured(
                &pre_configured_connections,
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                registry,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .is_ok());

            // We reload to ensure that the changes were written to disk
            let registry = config::Registry::from_file(registry.path()).unwrap();
            assert_eq!(
                registry
                    .get_connection(
                        &site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap()
                    )
                    .unwrap()
                    .receiver_port,
                1001
            );
        }

        #[test]
        fn test_baked_cas_are_trusted_for_the_registration() {
            let r = registry();
            let mut writable = r.writable();
            assert!(_register_pre_configured(
                &pre_configured_connections(true),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: false,
                    expected_root_certificates: vec![
                        String::from("root_cert"),
                        String::from("upcoming_site_ca"),
                    ],
                },
                &trusted_cas::BakedCAs::from(
                    [
                        "pre-baked-pull-site",
                        "pre-baked-pull-site-2",
                        "pre-baked-push-site",
                        "pre-baked-push-site-2",
                    ]
                    .map(|site| {
                        (
                            String::from(site),
                            vec![String::from("root_cert"), String::from("upcoming_site_ca")],
                        )
                    }),
                ),
            )
            .is_ok());
        }

        #[test]
        fn test_registered_locally_but_not_at_remote() -> AnyhowResult<()> {
            let r = registry();
            let mut writable = r.writable();
            let registry_before_registration = r.registry.clone();
            let pre_configured_connections = pre_configured_connections(true);
            assert!(_register_pre_configured(
                &pre_configured_connections,
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut writable,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: false,
                    expected_root_certificates: vec![String::from("root_cert")],
                },
                &trusted_cas::BakedCAs::new(),
            )
            .is_ok());

            // for any connection which was already present before registering the pre-configured
            // connections, we expect the uuid to change, because the remote says that we are not
            // registered --> re-registration
            for site_id in pre_configured_connections.connections.keys() {
                if let Some(connection_before_registration) =
                    registry_before_registration.get_connection(site_id)
                {
                    assert_ne!(
                        connection_before_registration.trust.uuid,
                        writable.get_connection(site_id).unwrap().trust.uuid
                    );
                }
            }
            Ok(())
        }
    }
}
