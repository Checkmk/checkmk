// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

use crate::config::UpdaterRegistration;
use crate::constants::CMK_UPDATE_AGENT_CMD;
use crate::site_spec::Protocol;
use crate::types::Credentials;
use crate::{
    agent_receiver_api::{self, RegistrationStatusV2},
    certs, config, misc, site_spec, types, version,
};
use anyhow::{bail, Context, Result as AnyhowResult};
use log::{error, info, warn};
use std::process::Command;
#[cfg(windows)]
use winreg::enums::{HKEY_LOCAL_MACHINE, KEY_READ, KEY_WOW64_64KEY};
#[cfg(windows)]
use winreg::RegKey;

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
    match &config.root_certificate {
        Some(cert) => {
            if config.trust_server_cert {
                eprintln!(
                    "--trust-cert is set, but a root certificate was given in the configuration \
                     and will be used to verify the server certificate."
                );
            }
            Ok(certs::ServerTrust::Root(cert.clone()))
        }
        None => {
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
            Ok(certs::ServerTrust::Confirmed(cert))
        }
    }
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
}

impl std::convert::From<agent_receiver_api::RegisterExistingResponse> for RegistrationResult {
    fn from(register_existing_response: agent_receiver_api::RegisterExistingResponse) -> Self {
        Self {
            root_cert: register_existing_response.root_cert,
            agent_cert: register_existing_response.agent_cert,
            connection_mode: register_existing_response.connection_mode,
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
                    });
                }
            }
        }
    }
}

#[derive(Clone)]
pub struct UpdaterRegistrationInput {
    pub site_id: site_spec::SiteID,
    pub credentials: Credentials,
    pub protocol: Protocol,
    pub hostname: String,
}

fn direct_registration(
    config: &config::RegistrationConnectionConfig,
    registration_input: &RegistrationInput,
    registry: &mut config::Registry,
    agent_rec_api: &impl agent_receiver_api::Registration,
    endpoint_call: &impl RegistrationEndpointCall,
) -> AnyhowResult<()> {
    let registration_result = endpoint_call.call(
        &site_spec::make_site_url(&config.site_id, &config.receiver_port)?,
        registration_input,
        agent_rec_api,
    )?;

    registry.register_connection(
        &registration_result.connection_mode,
        &config.site_id,
        config::TrustedConnectionWithRemote {
            trust: config::TrustedConnection {
                uuid: registration_input.uuid,
                private_key: registration_input.private_key.clone(),
                certificate: registration_result.agent_cert,
                root_cert: registration_result.root_cert,
            },
            receiver_port: config.receiver_port,
        },
    );

    registry.save()?;

    Ok(())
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
                root_cert: registration_result.root_cert,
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

pub fn register_existing(
    config: &config::RegisterExistingConfig,
    registry: &mut config::Registry,
) -> AnyhowResult<()> {
    let registration_input = prepare_registration(&config.connection_config, &InteractiveTrust {})?;
    direct_registration(
        &config.connection_config,
        &registration_input,
        registry,
        &agent_receiver_api::Api {
            use_proxy: config.connection_config.client_config.use_proxy,
        },
        &RegistrationCallExisting {
            host_name: &config.host_name,
        },
    )?;
    println!("Registration complete.");

    maybe_register_updater(
        &config.updater_registration,
        &registration_input.credentials,
        &config.connection_config,
        &config.host_name,
        registry,
    )?;
    Ok(())
}

pub fn register_new(
    config: &config::RegisterNewConfig,
    registry: &mut config::Registry,
) -> AnyhowResult<()> {
    let registration_input = prepare_registration(&config.connection_config, &InteractiveTrust {})?;
    let agent_rec_api = &agent_receiver_api::Api {
        use_proxy: config.connection_config.client_config.use_proxy,
    };
    direct_registration(
        &config.connection_config,
        &registration_input,
        registry,
        agent_rec_api,
        &RegistrationCallNew {
            agent_labels: &config.agent_labels,
        },
    )?;
    println!(
        "Registration complete. It may take few minutes until the newly created host and its services are visible in the site."
    );

    if matches!(config.updater_registration, UpdaterRegistration::Manual) {
        return Ok(());
    }

    // Look up the assigned hostname from the site after registration
    let hostname = get_registered_hostname(registry, agent_rec_api, &config.connection_config)?;

    maybe_register_updater(
        &config.updater_registration,
        &registration_input.credentials,
        &config.connection_config,
        &hostname,
        registry,
    )
}

pub fn register_pre_configured(
    pre_configured_connections: &config::PreConfiguredConnections,
    client_config: &config::ClientConfig,
    registry: &mut config::Registry,
    updater_registration: UpdaterRegistration,
) -> AnyhowResult<()> {
    _register_pre_configured(
        pre_configured_connections,
        client_config,
        registry,
        &RegistrationPreConfiguredImpl {},
        updater_registration,
    )
}

fn _register_pre_configured(
    pre_configured_connections: &config::PreConfiguredConnections,
    client_config: &config::ClientConfig,
    registry: &mut config::Registry,
    registration_pre_configured: &impl RegistrationPreConfigured,
    updater_registration: UpdaterRegistration,
) -> AnyhowResult<()> {
    for (site_id, pre_configured_connection) in pre_configured_connections.connections.iter() {
        if let Err(error) = process_pre_configured_connection(
            site_id,
            pre_configured_connection,
            &pre_configured_connections.agent_labels,
            client_config,
            registry,
            registration_pre_configured,
            &updater_registration,
        ) {
            error!(
                "Error while processing connection {}: {}",
                site_id,
                misc::anyhow_error_to_human_readable(&error)
            )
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
        .context("Failed to save registered connections")
}

trait RegistrationPreConfigured {
    fn register(
        &self,
        config: &config::RegisterNewConfig,
        registry: &mut config::Registry,
    ) -> AnyhowResult<()>;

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
        registry: &mut config::Registry,
    ) -> AnyhowResult<()> {
        register_new(config, registry)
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

fn process_pre_configured_connection(
    site_id: &site_spec::SiteID,
    pre_configured: &config::PreConfiguredConnection,
    agent_labels: &types::AgentLabels,
    client_config: &config::ClientConfig,
    registry: &mut config::Registry,
    registration_pre_configured: &impl RegistrationPreConfigured,
    updater_registration: &UpdaterRegistration,
) -> AnyhowResult<()> {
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
            return Ok(());
        }
    }

    let (username, password, one_time_token) = match &pre_configured.credentials {
        types::Credentials::UsernamePassword { username, password } => {
            (Some(username.clone()), Some(password.clone()), None)
        }
        types::Credentials::OneTimeToken { ott } => (None, None, Some(ott.clone())),
    };

    let registration_config = config::RegisterNewConfig::new(
        config::RegistrationConnectionConfig {
            site_id: site_id.clone(),
            receiver_port,
            username: username.clone(),
            password: password.clone(),
            one_time_token,
            root_certificate: Some(pre_configured.root_cert.clone()),
            trust_server_cert: false,
            client_config: client_config.clone(),
        },
        agent_labels.clone(),
        updater_registration.clone(),
    )?;

    registration_pre_configured.register(&registration_config, registry)?;
    info!("Registered new connection {}", site_id);

    Ok(())
}

fn delete_vanished_connections<'a>(
    registry: &mut config::Registry,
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

/// Retrieve the hostname for the already-registered connection.
/// Used to supply the hostname to the updater registration.
fn get_registered_hostname(
    registry: &mut config::Registry,
    agent_rec_api: &impl agent_receiver_api::RegistrationStatusV2,
    connection_config: &config::RegistrationConnectionConfig,
) -> AnyhowResult<String> {
    let site_url =
        site_spec::make_site_url(&connection_config.site_id, &connection_config.receiver_port)?;

    let connection = match registry.get_connection_as_mut(&connection_config.site_id) {
        Some(conn) => conn,
        None => {
            bail!(
                "Cannot get registered connection for site {}. Skipping updater registration.",
                connection_config.site_id
            );
        }
    };

    let response = agent_rec_api.registration_status_v2(&site_url, &connection.trust)?;

    match response {
        agent_receiver_api::RegistrationStatusV2Response::Registered(r) => Ok(r.hostname),
        _ => bail!(
            "Cannot get hostname from registration status response for site {}. Skipping updater registration.",
            connection_config.site_id
        ),
    }
}

/// Check whether the agent updater is already registered by calling
/// `cmk-update-agent show-config --json` and looking for a non-null `host_secret`
/// in the state file section of the output.
///
/// Returns `true` if the updater appears to be already registered (host_secret is present and
/// non-null), `false` if it is not yet registered (registration can proceed).
/// On any unexpected output, logs a warning and returns `true` to skip registration safely.
fn is_updater_registered(cmk_update_agent_path: &str) -> bool {
    let mut cmd = Command::new(cmk_update_agent_path);
    if cfg!(windows) {
        cmd.arg("updater");
    }
    cmd.arg("show-config")
        .arg("--json")
        .stdin(std::process::Stdio::null());

    let output = match cmd.output() {
        Ok(o) => o,
        Err(e) => {
            warn!(
                "Failed to execute '{} show-config --json': {}. Skipping updater registration.",
                CMK_UPDATE_AGENT_CMD, e
            );
            return true;
        }
    };

    let stdout = String::from_utf8_lossy(&output.stdout);

    let config: serde_json::Value = match serde_json::from_str(stdout.trim()) {
        Ok(v) => v,
        Err(e) => {
            warn!(
                "Failed to parse JSON from '{} show-config --json': {}. Skipping updater registration.",
                CMK_UPDATE_AGENT_CMD, e
            );
            return true;
        }
    };

    // host_secret absent or null in state file → not registered
    !matches!(
        config
            .get("cmk-update-agent.state")
            .and_then(|s| s.get("config"))
            .and_then(|c| c.get("host_secret")),
        None | Some(serde_json::Value::Null)
    )
}

/// Perform updater registration according to the configured `UpdaterRegistration` mode.
///
/// - `Keep`: only register if the updater is not yet registered (check status first).
/// - `Overwrite`: always register.
/// - `Manual`: do nothing.
fn maybe_register_updater(
    updater_registration: &UpdaterRegistration,
    credentials: &Credentials,
    connection_config: &config::RegistrationConnectionConfig,
    hostname: &str,
    registry: &mut config::Registry,
) -> AnyhowResult<()> {
    if matches!(updater_registration, UpdaterRegistration::Manual) {
        return Ok(());
    }

    let protocol =
        site_spec::discover_protocol(&connection_config.site_id, &connection_config.client_config)?;

    let updater_input = UpdaterRegistrationInput {
        site_id: connection_config.site_id.clone(),
        credentials: credentials.clone(),
        hostname: hostname.to_string(),
        protocol,
    };

    if matches!(updater_registration, UpdaterRegistration::Keep) {
        let agent_updater_executable = match get_agent_updater_executable() {
            Ok(path) => path,
            Err(e) => {
                warn!(
                    "You requested to register for automatic updates, \
                    but the agent updater is not found. \
                    Skipping agent updater registration. ({})",
                    e
                );
                return Ok(());
            }
        };

        if is_updater_registered(&agent_updater_executable) {
            println!(
                "Agent updater already registered for site {}. Skipping re-registration.",
                connection_config.site_id
            );
            return Ok(());
        }
    }

    register_updater_subprocess(&updater_input, registry)
}

fn _prepare_register_updater_cmd(
    updater_registration_config: &UpdaterRegistrationInput,
    cmk_update_agent_path: &str,
    password_file_path: &std::path::Path,
) -> AnyhowResult<Command> {
    let mut cmd = Command::new(cmk_update_agent_path);
    #[cfg(windows)]
    {
        cmd.arg("updater");
    }
    cmd.arg("register")
        .arg("-s")
        .arg(&updater_registration_config.site_id.server)
        .arg("-i")
        .arg(&updater_registration_config.site_id.site)
        .arg("-H")
        .arg(&updater_registration_config.hostname);
    match &updater_registration_config.credentials {
        Credentials::UsernamePassword { username, .. } => {
            cmd.arg("-U")
                .arg(username)
                .arg("-p")
                .arg(updater_registration_config.protocol.as_str())
                // this is a temporary solution, will be replaced with a more secure one in the future
                .arg("--password-file")
                .arg(password_file_path);
        }
        Credentials::OneTimeToken { ott } => {
            cmd.arg("-p")
                .arg(updater_registration_config.protocol.as_str())
                .arg("--ott")
                .arg(ott);
        }
    }
    cmd.stdin(std::process::Stdio::null());
    Ok(cmd)
}

#[cfg(unix)]
fn find_file_relatively(cmk_update_agent_cmd: &str) -> AnyhowResult<String> {
    let current_exe = std::env::current_exe().context("Failed to get current executable path")?;

    let agent_bin_dir = current_exe
        .parent()
        .context("Failed to get parent directory of current executable")?;

    let local_path = agent_bin_dir.join(cmk_update_agent_cmd);
    if local_path.exists() {
        info!(
            "Found {} in same directory as cmk-agent-ctl",
            cmk_update_agent_cmd
        );
        return Ok(local_path.to_string_lossy().to_string());
    }

    // Fallback
    info!("Checking PATH for {}", cmk_update_agent_cmd);
    if !Command::new("which")
        .arg(cmk_update_agent_cmd)
        .output()
        .context("Failed to execute 'which' command")?
        .status
        .success()
    {
        bail!(
            "{} not found in same directory or PATH",
            cmk_update_agent_cmd
        );
    }

    info!("Found {} in PATH", cmk_update_agent_cmd);
    Ok(cmk_update_agent_cmd.to_string())
}

fn get_agent_updater_executable() -> AnyhowResult<String> {
    #[cfg(unix)]
    return find_file_relatively(CMK_UPDATE_AGENT_CMD);
    #[cfg(windows)]
    // On Windows, the agent updater is invoked with `check_mk_agent.exe updater`,
    // so the executable we need is the windows agent
    return get_windows_agent_executable();
}

#[cfg(windows)]
fn get_windows_agent_executable() -> AnyhowResult<String> {
    // Windows agent controller is invoked either from install dir (manual calls),
    // or runtime dir (Windows agent subprocess),
    // so we can't retrieve the windows agent exe relatively.
    let key = RegKey::predef(HKEY_LOCAL_MACHINE).open_subkey_with_flags(
        r"SYSTEM\CurrentControlSet\Services\CheckmkService",
        KEY_READ | KEY_WOW64_64KEY,
    )?;
    let raw: String = key.get_value("ImagePath")?;
    Ok(raw.trim().trim_matches('"').to_string())
}

pub fn register_updater_subprocess(
    updater_registration_config: &UpdaterRegistrationInput,
    registry: &mut config::Registry,
) -> AnyhowResult<()> {
    let agent_updater_executable = match get_agent_updater_executable() {
        Ok(path) => path,
        Err(e) => {
            warn!(
                "You requested to register for automatic updates, \
                   but the Agent Updater is not found. \
                   Skipping Agent Updater registration. ({})",
                e
            );
            return Ok(()); // Skip updater registration gracefully
        }
    };

    let runtime_dir = registry
        .path()
        .parent()
        .expect("Failed to get runtime directory");
    let password_file_path = runtime_dir.join(".pwd");

    // A one-time token is passed on the command line instead: it is short-lived,
    // scoped to a single host and already visible in this process' command line.
    if let Credentials::UsernamePassword { password, .. } = &updater_registration_config.credentials
    {
        config::write_restricted(&password_file_path, password.as_bytes(), 0o600)
            .context("Failed to write password to temporary file")?;
    }

    let result = (|| {
        let mut cmd = match _prepare_register_updater_cmd(
            updater_registration_config,
            &agent_updater_executable,
            &password_file_path,
        ) {
            Ok(cmd) => cmd,
            Err(e) => {
                warn!(
                    "Warning: can't build {} command, error: {}",
                    CMK_UPDATE_AGENT_CMD, e
                );
                return Ok(()); // Skip updater registration gracefully
            }
        };

        println!("Attempting to register Agent Updater...",);
        let output = cmd.output().context(format!(
            "Failed to execute {CMK_UPDATE_AGENT_CMD} register command"
        ))?;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            if stderr.contains("unrecognized arguments: --ott") {
                warn!(
                    "Agent Updater registration failed: The installed agent updater does not \
                    support registration with a one-time token yet. Please update the agent \
                    or register the agent updater manually with user credentials. ({})",
                    stderr
                );
            } else {
                warn!("Agent Updater registration failed: {}", stderr);
            }
            return Ok(());
        }

        println!("Agent Updater registration complete.",);
        Ok(())
    })();

    let _ = std::fs::remove_file(&password_file_path);

    result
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
        root_certificate: Option<String>,
        password: Option<String>,
        trust_server_cert: bool,
    ) -> config::RegistrationConnectionConfig {
        config::RegistrationConnectionConfig {
            site_id: site_id(),
            receiver_port: PORT,
            username: Some(String::from(USERNAME)),
            password,
            one_time_token: None,
            root_certificate,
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
                    &registration_connection_config(None, None, false),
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
                    &registration_connection_config(None, Some(String::from("password")), true),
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
                    &registration_connection_config(None, None, false),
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
                    &registration_connection_config(None, None, false),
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
                None, None, true, /* no question about the server certificate */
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
                    Some(String::from("root_certificate")),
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
                &registration_connection_config(Some(String::from("root_certificate")), None, true),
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

        #[test]
        fn test_existing() {
            let mut r = TestRegistry::new();
            let registry = &mut r.registry;
            let registration_config = registration_connection_config(None, None, false);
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
            let mut r = TestRegistry::new();
            let registry = &mut r.registry;
            let registration_config = registration_connection_config(
                Some(String::from("root_certificate")),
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
                    expected_trust: certs::ServerTrust::Root(String::from("root_certificate")),
                    expected_registration_method: Some(RegistrationMethod::New),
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
                    connection_config: registration_connection_config(None, None, true),
                    host_name: String::from(HOST_NAME),
                    updater_registration: UpdaterRegistration::Manual,
                },
                &MockApi {
                    root_cert: String::from(crate::constants::TEST_ROOT_CERT),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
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
            let mut r = TestRegistry::new();
            let registration_config = registration_connection_config(None, None, false);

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
                &mut r.registry,
                &MockApi {
                    root_cert: expired_cert(),
                    expected_trust: certs::ServerTrust::Confirmed(String::from(SERVER_CERT)),
                    expected_registration_method: Some(RegistrationMethod::Existing),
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
            let mut r = TestRegistry::new();
            let registration_config = registration_connection_config(
                Some(String::from("root_certificate")),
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
                &mut r.registry,
                &MockApi {
                    root_cert: expired_cert(),
                    expected_trust: certs::ServerTrust::Root(String::from("root_certificate")),
                    expected_registration_method: Some(RegistrationMethod::New),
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
        }

        impl RegistrationPreConfigured for MockRegistrationPreConfiguredImpl {
            fn register(
                &self,
                config: &config::RegisterNewConfig,
                registry: &mut config::Registry,
            ) -> AnyhowResult<()> {
                assert!(config.connection_config.password.is_some());
                assert!(config.connection_config.root_certificate.is_some());
                assert!(!config.connection_config.trust_server_cert);
                assert_eq!(config.agent_labels.get("key").unwrap(), "value");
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
                            uuid: uuid::Uuid::new_v4(),
                            private_key: String::from("private_key"),
                            certificate: String::from("certificate"),
                            root_cert: String::from("root_cert"),
                        },
                        receiver_port: config.connection_config.receiver_port,
                    },
                );
                Ok(())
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
            registry: &mut config::Registry,
        ) {
            // We reload to ensure that the changes were written to disk
            let mut registry = config::Registry::from_file(registry.path()).unwrap();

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
                    .get_connection_as_mut(
                        &site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap()
                    )
                    .unwrap()
                    .receiver_port,
                1001
            );
            assert_eq!(
                registry
                    .get_connection_as_mut(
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
            let mut r = registry();
            assert!(_register_pre_configured(
                &pre_configured_connections(true),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut r.registry,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true
                },
                UpdaterRegistration::Manual,
            )
            .is_ok());
            test_registry_after_registration(true, &mut r.registry)
        }

        #[test]
        fn test_remove_vanished_connections() {
            let mut r = registry();
            assert!(_register_pre_configured(
                &pre_configured_connections(false),
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut r.registry,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true
                },
                UpdaterRegistration::Manual,
            )
            .is_ok());
            test_registry_after_registration(false, &mut r.registry)
        }

        #[test]
        fn test_port_update_only() {
            let mut r = TestRegistry::new();
            let registry = &mut r.registry;
            registry.register_connection(
                &config::ConnectionMode::Pull,
                &site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap(),
                config::TrustedConnectionWithRemote::from(uuid::Uuid::new_v4()),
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
            assert!(_register_pre_configured(
                &pre_configured_connections,
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                registry,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: true
                },
                UpdaterRegistration::Manual,
            )
            .is_ok());

            // We reload to ensure that the changes were written to disk
            let mut registry = config::Registry::from_file(registry.path()).unwrap();
            assert_eq!(
                registry
                    .get_connection_as_mut(
                        &site_spec::SiteID::from_str("server/pre-baked-pull-site").unwrap()
                    )
                    .unwrap()
                    .receiver_port,
                1001
            );
        }

        #[test]
        fn test_registered_locally_but_not_at_remote() -> AnyhowResult<()> {
            let mut r = registry();
            let registry_before_registration = r.registry.clone();
            let pre_configured_connections = pre_configured_connections(true);
            assert!(_register_pre_configured(
                &pre_configured_connections,
                &config::ClientConfig {
                    use_proxy: false,
                    validate_api_cert: false,
                },
                &mut r.registry,
                &MockRegistrationPreConfiguredImpl {
                    is_registered_at_remote: false
                },
                UpdaterRegistration::Manual,
            )
            .is_ok());

            // for any connection which was already present before registering the pre-configured
            // connections, we expect the uuid to change, because the remote says that we are not
            // registered --> re-registration
            for site_id in pre_configured_connections.connections.keys() {
                if let Some(connection_before_registration) =
                    registry_before_registration.get(site_id)
                {
                    assert_ne!(
                        connection_before_registration.trust.uuid,
                        r.registry.get(site_id).unwrap().trust.uuid
                    );
                }
            }
            Ok(())
        }
    }

    mod test_prepare_register_updater_cmd {
        use super::*;
        use std::ffi::OsStr;

        #[test]
        fn test_prepare_register_updater_cmd() {
            let site_id = site_spec::SiteID {
                server: "test-server".to_string(),
                site: "test-site".to_string(),
            };
            let protocol = site_spec::Protocol::Http;
            let test_password_file = std::path::Path::new("/tmp/test-password-file");

            let cmd = _prepare_register_updater_cmd(
                &UpdaterRegistrationInput {
                    site_id: site_id.clone(),
                    credentials: types::Credentials::username_password(
                        "test-user".to_string(),
                        "test-password".to_string(),
                    ),
                    hostname: "test-host".to_string(),
                    protocol,
                },
                CMK_UPDATE_AGENT_CMD,
                test_password_file,
            )
            .unwrap();

            let args: Vec<&OsStr> = cmd.get_args().collect();

            #[cfg(windows)]
            let expected_args = [
                "updater",
                "register",
                "-s",
                "test-server",
                "-i",
                "test-site",
                "-H",
                "test-host",
                "-U",
                "test-user",
                "-p",
                "http",
                "--password-file",
                test_password_file.to_str().unwrap(),
            ];
            #[cfg(unix)]
            let expected_args = [
                "register",
                "-s",
                "test-server",
                "-i",
                "test-site",
                "-H",
                "test-host",
                "-U",
                "test-user",
                "-p",
                "http",
                "--password-file",
                test_password_file.to_str().unwrap(),
            ];

            assert_eq!(cmd.get_program(), CMK_UPDATE_AGENT_CMD);
            assert_eq!(args.len(), expected_args.len());

            for (actual, expected) in args.iter().zip(expected_args.iter()) {
                assert_eq!(actual, expected);
            }
        }

        #[test]
        fn test_prepare_register_updater_cmd_with_ott() {
            let site_id = site_spec::SiteID {
                server: "test-server".to_string(),
                site: "test-site".to_string(),
            };
            let protocol = site_spec::Protocol::Http;
            let test_password_file = std::path::Path::new("/tmp/test-password-file");

            let cmd = _prepare_register_updater_cmd(
                &UpdaterRegistrationInput {
                    site_id: site_id.clone(),
                    credentials: types::Credentials::one_time_token("0:test-token".to_string()),
                    hostname: "test-host".to_string(),
                    protocol,
                },
                CMK_UPDATE_AGENT_CMD,
                test_password_file,
            )
            .unwrap();

            let args: Vec<&OsStr> = cmd.get_args().collect();

            #[cfg(windows)]
            let expected_args = [
                "updater",
                "register",
                "-s",
                "test-server",
                "-i",
                "test-site",
                "-H",
                "test-host",
                "-p",
                "http",
                "--ott",
                "0:test-token",
            ];
            #[cfg(unix)]
            let expected_args = [
                "register",
                "-s",
                "test-server",
                "-i",
                "test-site",
                "-H",
                "test-host",
                "-p",
                "http",
                "--ott",
                "0:test-token",
            ];

            assert_eq!(cmd.get_program(), CMK_UPDATE_AGENT_CMD);
            assert_eq!(args.len(), expected_args.len());

            for (actual, expected) in args.iter().zip(expected_args.iter()) {
                assert_eq!(actual, expected);
            }
        }
    }
}
