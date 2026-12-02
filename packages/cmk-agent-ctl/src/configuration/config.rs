// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

use crate::agent_receiver_api::AgentUpdateAuthorization;
use crate::configuration::write_lock::WriteLock;
use crate::{certs, cli, constants, setup, site_spec, types};
use anyhow::{bail, Context, Result as AnyhowResult};
use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde::Serialize;
use serde_with::DisplayFromStr;
use std::collections::HashMap;
use std::fmt;
use std::fs;
use std::io;
use std::num::NonZeroU32;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

pub trait JSONLoader: DeserializeOwned {
    fn load(path: &Path) -> AnyhowResult<Self> {
        Ok(serde_json::from_str(&fs::read_to_string(path)?)?)
    }
}

pub trait JSONLoaderMissingSafe: JSONLoader + Default {
    fn load_missing_safe(path: &Path) -> AnyhowResult<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        Self::load(path)
    }
}

pub trait TOMLLoader: DeserializeOwned {
    fn load(path: &Path) -> AnyhowResult<Self> {
        Ok(toml::from_str(&fs::read_to_string(path)?)?)
    }
}

pub trait TOMLLoaderMissingSafe: TOMLLoader + Default {
    fn load_missing_safe(path: &Path) -> AnyhowResult<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        Self::load(path)
    }
}

/// A writer holds the registry lock through its calls to a site, each of
/// which may take up to 30 seconds.
const REGISTRY_LOCK_ATTEMPTS: NonZeroU32 = NonZeroU32::new(600).unwrap();
const REGISTRY_LOCK_RETRY_DELAY: Duration = Duration::from_millis(500);

pub fn tmp_path_for_atomical_save(path: &Path) -> PathBuf {
    let mut tmp_path = path.to_owned();
    let mut extension = path.extension().unwrap_or_default().to_owned();
    extension.push(".tmp");
    tmp_path.set_extension(extension);
    tmp_path
}

/// Write `contents` to `path`, restricted to `mode` from the moment the file
/// comes into existence.
///
/// `mode` applies to the creation only and is masked by the umask. A
/// temporary file left behind by an interrupted save keeps the mode it was
/// created with, so [`fs::File::set_permissions`] narrows it before the write.
#[cfg(unix)]
pub fn write_restricted(path: &Path, contents: &[u8], mode: u32) -> io::Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;

    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(mode)
        .open(path)?;
    file.set_permissions(fs::Permissions::from_mode(mode))?;
    file.write_all(contents)
}

/// Write `contents` to `path`. Windows inherits the permissions of the
/// directory, which the installer owns.
#[cfg(windows)]
pub fn write_restricted(path: &Path, contents: &[u8], _mode: u32) -> io::Result<()> {
    fs::write(path, contents)
}

pub struct RegisterExistingConfig {
    pub connection_config: RegistrationConnectionConfig,
    pub host_name: String,
}

impl RegisterExistingConfig {
    pub fn new(
        runtime_config: RuntimeConfig,
        register_opts: cli::RegisterOpts,
    ) -> AnyhowResult<Self> {
        Ok(Self {
            connection_config: RegistrationConnectionConfig::from_register_opts(
                runtime_config,
                register_opts.connection_opts,
            )?,
            host_name: register_opts.hostname,
        })
    }
}

pub struct RegisterNewConfig {
    pub connection_config: RegistrationConnectionConfig,
    pub agent_labels: types::AgentLabels,
}

impl RegisterNewConfig {
    pub fn new(
        connection_config: RegistrationConnectionConfig,
        agent_labels: types::AgentLabels,
    ) -> AnyhowResult<Self> {
        Ok(Self {
            connection_config,
            agent_labels: Self::enrich_with_automatic_agent_labels(agent_labels)?,
        })
    }

    fn automatic_agent_labels() -> AnyhowResult<types::AgentLabels> {
        Ok(types::AgentLabels::from([
            (
                String::from("cmk/hostname-simple"),
                String::from(
                    gethostname::gethostname()
                        .to_str()
                        .context("Failed to transform host name to str")?,
                ),
            ),
            (
                String::from("cmk/os-family"),
                String::from(std::env::consts::OS),
            ),
        ]))
    }

    fn enrich_with_automatic_agent_labels(
        user_defined_agent_labels: types::AgentLabels,
    ) -> AnyhowResult<types::AgentLabels> {
        let mut agent_labels = Self::automatic_agent_labels()?;
        agent_labels.extend(user_defined_agent_labels);
        Ok(agent_labels)
    }
}

#[derive(Clone)]
pub struct RegistrationConnectionConfig {
    pub site_id: site_spec::SiteID,
    pub receiver_port: u16,
    pub username: Option<String>,
    pub password: Option<String>,
    pub one_time_token: Option<String>,
    /// If empty, the registration fetches the certificate of the agent receiver and accepts only
    /// this certificate.
    pub root_certificates: Vec<String>,
    pub trust_server_cert: bool,
    pub client_config: ClientConfig,
}

impl RegistrationConnectionConfig {
    pub fn from_register_opts(
        runtime_config: RuntimeConfig,
        connection_opts: cli::RegisterConnectionOpts,
    ) -> AnyhowResult<Self> {
        Self::from_parts(
            runtime_config,
            connection_opts.target,
            connection_opts.auth.user,
            connection_opts.auth.password,
            connection_opts.auth.one_time_token,
        )
    }

    pub fn from_register_new_opts(
        runtime_config: RuntimeConfig,
        connection_opts: cli::RegisterNewConnectionOpts,
    ) -> AnyhowResult<Self> {
        Self::from_parts(
            runtime_config,
            connection_opts.target,
            Some(connection_opts.auth.user),
            connection_opts.auth.password,
            None,
        )
    }

    fn from_parts(
        runtime_config: RuntimeConfig,
        endpoint_opts: cli::RegistrationEndpointOpts,
        username: Option<String>,
        password: Option<String>,
        one_time_token: Option<String>,
    ) -> AnyhowResult<Self> {
        let site_id = site_spec::SiteID {
            server: endpoint_opts.server_spec.server,
            site: endpoint_opts.site,
        };
        let client_config = ClientConfig::new(
            runtime_config,
            endpoint_opts.client_opts,
            Some(endpoint_opts.reg_client_opts),
        );
        let receiver_port = (if let Some(p) = endpoint_opts.server_spec.port {
            Ok(p)
        } else {
            site_spec::discover_receiver_port(&site_id, &client_config)
        })?;
        if one_time_token.is_none() && username.is_none() {
            bail!("Either username/password or a one-time token must be provided");
        }
        Ok(Self {
            site_id,
            receiver_port,
            username,
            password,
            one_time_token,
            root_certificates: vec![],
            trust_server_cert: endpoint_opts.trust_server_cert,
            client_config,
        })
    }
}

#[derive(Deserialize)]
pub struct PreConfiguredConnections {
    pub connections: HashMap<site_spec::SiteID, PreConfiguredConnection>,
    pub agent_labels: types::AgentLabels,
    pub keep_existing_connections: bool,
}

impl JSONLoader for PreConfiguredConnections {}

#[derive(Deserialize, Clone)]
pub struct PreConfiguredConnection {
    pub port: Option<u16>,
    pub credentials: types::Credentials,
    pub root_cert: String,
}

/// What the registrations of a run do about the two agent updaters.
///
/// Both updaters follow the same rule, and each variant describes its effect
/// on each updater separately. "First" and "last" refer to the connections
/// that the run added, in order. `register` and `register-new` add one
/// connection. The daemon adds one per new pre-configured connection.
///
/// For the integrated updater, only a connection whose registration the site
/// authorized for agent updates counts. The update source stays only as long as
/// the registry holds its connection.
#[derive(Deserialize, Clone, Debug, PartialEq, Default)]
#[serde(rename_all = "snake_case")]
pub enum UpdaterRegistration {
    /// The existing registration wins.
    ///
    /// - Python updater: registered for the first connection, unless it is
    ///   registered already.
    /// - Integrated updater: the update source stays. Without a source, the
    ///   first connection becomes the source.
    Keep,
    /// The newest registration wins.
    ///
    /// - Python updater: registered for the last connection. This registration
    ///   replaces an existing one.
    /// - Integrated updater: the last connection becomes the update source. A
    ///   run without an authorized connection leaves the source as it is.
    Overwrite,
    /// The controller leaves the updaters alone.
    ///
    /// - Python updater: not registered.
    /// - Integrated updater: no connection becomes the update source. The
    ///   existing source stays.
    #[default]
    Manual,
}

#[derive(Deserialize, Clone, Default)]
pub struct RuntimeConfig {
    #[serde(default)]
    allowed_ip: Option<Vec<String>>,

    #[serde(default)]
    pull_port: Option<u16>,

    #[serde(default)]
    detect_proxy: Option<bool>,

    #[serde(default)]
    validate_api_cert: Option<bool>,

    #[serde(default)]
    updater_registration: Option<UpdaterRegistration>,
}

impl RuntimeConfig {
    /// The Registration option as `cmk-agent-ctl.toml` configures it.
    pub fn configured_updater_registration(&self) -> UpdaterRegistration {
        self.updater_registration.clone().unwrap_or_default()
    }

    /// The Registration option of a registration command.
    ///
    /// `--automatic-updates` states the intent of the user explicitly, so it
    /// overrides the configuration with "overwrite".
    pub fn updater_registration(&self, automatic_updates: bool) -> UpdaterRegistration {
        if automatic_updates {
            UpdaterRegistration::Overwrite
        } else {
            self.configured_updater_registration()
        }
    }
}

impl TOMLLoader for RuntimeConfig {}
impl TOMLLoaderMissingSafe for RuntimeConfig {}

#[derive(Clone)]
pub struct ClientConfig {
    pub use_proxy: bool,
    pub validate_api_cert: bool,
}

impl ClientConfig {
    pub fn new(
        runtime_config: RuntimeConfig,
        client_opts: cli::ClientOpts,
        reg_client_opts: Option<cli::RegistrationClientOpts>,
    ) -> ClientConfig {
        ClientConfig {
            use_proxy: client_opts.detect_proxy || runtime_config.detect_proxy.unwrap_or(false),
            validate_api_cert: (if let Some(reg_client_opts) = reg_client_opts {
                reg_client_opts.validate_api_cert
            } else {
                false
            }) || runtime_config.validate_api_cert.unwrap_or(false),
        }
    }
}

pub struct PullConfig {
    pub allowed_ip: Vec<String>,
    pub port: u16,
    pub max_connections: usize,
    pub connection_timeout: u64,
    pub agent_channel: types::AgentChannel,
    registry: Registry,
}

impl PullConfig {
    pub fn new(
        runtime_config: RuntimeConfig,
        pull_opts: cli::PullOpts,
        registry: Registry,
    ) -> AnyhowResult<PullConfig> {
        let allowed_ip = runtime_config.allowed_ip.unwrap_or_default();
        let port = pull_opts
            .port
            .or(runtime_config.pull_port)
            .unwrap_or(constants::DEFAULT_PULL_PORT);
        #[cfg(unix)]
        let agent_channel = setup::agent_channel();
        #[cfg(windows)]
        let agent_channel = pull_opts.agent_channel.unwrap_or_else(setup::agent_channel);
        Ok(PullConfig {
            allowed_ip,
            port,
            max_connections: setup::max_connections(),
            connection_timeout: setup::connection_timeout(),
            agent_channel,
            registry,
        })
    }

    pub fn refresh(&mut self) -> AnyhowResult<bool> {
        self.registry.refresh()
    }

    pub fn allow_legacy_pull(&self) -> bool {
        self.registry.is_legacy_pull_active()
    }

    pub fn get_pull_connections(&self) -> impl Iterator<Item = &TrustedConnection> {
        self.registry.get_pull_connections()
    }

    pub fn has_connections(&self) -> bool {
        !self.registry.is_pull_empty()
    }
}

#[derive(Clone)]
pub struct Registry {
    connections: RegisteredConnections,
    path: PathBuf,
    last_reload: Option<SystemTime>,
    legacy_pull_marker: LegacyPullMarker,
}

impl Registry {
    pub fn path(&self) -> &Path {
        &self.path
    }

    fn new(path: impl AsRef<Path>) -> AnyhowResult<Self> {
        Ok(Self {
            connections: RegisteredConnections::default(),
            path: PathBuf::from(path.as_ref()),
            last_reload: None,
            legacy_pull_marker: LegacyPullMarker::new(Self::make_path_legacy_pull_marker(path)?),
        })
    }

    pub fn from_file(path: impl AsRef<Path>) -> AnyhowResult<Self> {
        Ok(Self {
            connections: RegisteredConnections::load_missing_safe(path.as_ref())?,
            path: PathBuf::from(path.as_ref()),
            last_reload: mtime(path.as_ref())?,
            legacy_pull_marker: LegacyPullMarker::new(Self::make_path_legacy_pull_marker(path)?),
        })
    }

    pub fn refresh(&mut self) -> AnyhowResult<bool> {
        match (mtime(&self.path)?, self.last_reload) {
            (Some(now), Some(then)) => {
                match now.duration_since(then) {
                    Ok(time) if time.is_zero() => {
                        // No change.
                        Ok(false)
                    }
                    _ => {
                        // This also covers Err(_), which means "negative time".
                        // This may occur due to clock adjustments.
                        // Force reload in this case.
                        // Otherwise, we have a regular posive duration, which means
                        // that our registration was touched.
                        self.reload()?;
                        Ok(true)
                    }
                }
            }

            (None, None) => {
                // Still no file there -> No change.
                Ok(false)
            }

            _ => {
                // File was deleted or is new
                self.reload()?;
                Ok(true)
            }
        }
    }

    pub fn is_standard_pull_empty(&self) -> bool {
        self.connections.pull.is_empty()
    }

    pub fn is_imported_pull_empty(&self) -> bool {
        self.connections.pull_imported.is_empty()
    }

    pub fn is_pull_empty(&self) -> bool {
        self.is_standard_pull_empty() & self.is_imported_pull_empty()
    }

    pub fn is_push_empty(&self) -> bool {
        self.connections.push.is_empty()
    }

    pub fn is_empty(&self) -> bool {
        self.is_push_empty() & self.is_pull_empty()
    }

    pub fn get_standard_pull_connections(
        &self,
    ) -> impl Iterator<Item = (&site_spec::SiteID, &TrustedConnectionWithRemote)> {
        self.connections.pull.iter()
    }

    pub fn get_imported_pull_connections(&self) -> impl Iterator<Item = &TrustedConnection> {
        self.connections.pull_imported.iter()
    }

    pub fn get_pull_connections(&self) -> impl Iterator<Item = &TrustedConnection> {
        self.connections
            .pull
            .values()
            .map(|c| &c.trust)
            .chain(self.connections.pull_imported.iter())
    }

    pub fn get_push_connections(
        &self,
    ) -> impl Iterator<Item = (&site_spec::SiteID, &TrustedConnectionWithRemote)> {
        self.connections.push.iter()
    }

    pub fn get_registered_site_ids(&self) -> impl Iterator<Item = &site_spec::SiteID> {
        self.connections
            .pull
            .keys()
            .chain(self.connections.push.keys())
    }

    pub fn get_connection(
        &self,
        site_id: &site_spec::SiteID,
    ) -> Option<&TrustedConnectionWithRemote> {
        self.connections
            .pull
            .get(site_id)
            .or_else(|| self.connections.push.get(site_id))
    }

    pub fn is_legacy_pull_active(&self) -> bool {
        self.is_empty() && self.legacy_pull_marker.exists()
    }

    pub fn retrieve_standard_connection_by_uuid(
        &self,
        uuid: &uuid::Uuid,
    ) -> Option<site_spec::SiteID> {
        for (site_id, connection) in self
            .get_push_connections()
            .chain(self.get_standard_pull_connections())
        {
            if &connection.trust.uuid == uuid {
                return Some(site_id.clone());
            }
        }
        None
    }

    fn make_tmp_path_for_save(&self) -> PathBuf {
        tmp_path_for_atomical_save(&self.path)
    }

    fn make_path_legacy_pull_marker(registry_path: impl AsRef<Path>) -> AnyhowResult<PathBuf> {
        Ok(registry_path
            .as_ref()
            .parent()
            .context("Failed to determine parent path of connection registry")?
            .join("allow-legacy-pull"))
    }

    fn reload(&mut self) -> AnyhowResult<()> {
        self.connections = RegisteredConnections::load_missing_safe(&self.path)?;
        self.last_reload = mtime(&self.path)?;
        Ok(())
    }

    /// Take `registered_connections.lock`, then load: the connections are read
    /// only once no other writer can change them.
    pub fn writable(path: impl AsRef<Path>) -> AnyhowResult<WritableRegistry> {
        let lock = Self::lock(path.as_ref())?;
        Ok(WritableRegistry {
            registry: Self::from_file(path)?,
            _serialisation_lock: lock,
        })
    }

    /// Take `registered_connections.lock` without reading the file, which may
    /// still be in the legacy format.
    pub(super) fn writable_empty(path: impl AsRef<Path>) -> AnyhowResult<WritableRegistry> {
        let lock = Self::lock(path.as_ref())?;
        Ok(WritableRegistry {
            registry: Self::new(path)?,
            _serialisation_lock: lock,
        })
    }

    fn lock(path: &Path) -> AnyhowResult<WriteLock> {
        WriteLock::acquire(
            &path.with_extension("lock"),
            REGISTRY_LOCK_ATTEMPTS,
            REGISTRY_LOCK_RETRY_DELAY,
        )
    }
}

/// A [`Registry`] that holds `registered_connections.lock`, loaded after
/// taking it. It keeps the lock until it is dropped, so that no other writer
/// saves in between.
pub struct WritableRegistry {
    registry: Registry,
    _serialisation_lock: WriteLock,
}

impl std::ops::Deref for WritableRegistry {
    type Target = Registry;

    fn deref(&self) -> &Registry {
        &self.registry
    }
}

impl WritableRegistry {
    pub fn save(&self) -> io::Result<()> {
        let tmp_path = self.registry.make_tmp_path_for_save();
        write_restricted(
            &tmp_path,
            serde_json::to_string_pretty(&self.registry.connections)?.as_bytes(),
            0o600,
        )?;
        fs::rename(&tmp_path, &self.registry.path)?;
        self.registry.legacy_pull_marker.remove()
    }

    pub fn get_standard_connections_as_mut(
        &mut self,
    ) -> impl Iterator<Item = (&site_spec::SiteID, &mut TrustedConnectionWithRemote)> {
        self.registry
            .connections
            .push
            .iter_mut()
            .chain(self.registry.connections.pull.iter_mut())
    }

    pub fn get_connection_as_mut(
        &mut self,
        site_id: &site_spec::SiteID,
    ) -> Option<&mut TrustedConnectionWithRemote> {
        self.registry
            .connections
            .pull
            .get_mut(site_id)
            .or_else(|| self.registry.connections.push.get_mut(site_id))
    }

    pub fn register_connection(
        &mut self,
        connection_mode: &ConnectionMode,
        site_id: &site_spec::SiteID,
        connection: TrustedConnectionWithRemote,
    ) {
        self.registry
            .connections
            .register(connection_mode, site_id, connection);
    }

    pub fn register_imported_connection(&mut self, connection: TrustedConnection) {
        self.registry.connections.pull_imported.insert(connection);
    }

    pub fn delete_standard_connection(&mut self, site_id: &site_spec::SiteID) -> AnyhowResult<()> {
        if self.registry.connections.push.remove(site_id).is_some() {
            println!("Deleted push connection '{site_id}'");
            return Ok(());
        }
        if self.registry.connections.pull.remove(site_id).is_some() {
            println!("Deleted pull connection '{site_id}'");
            return Ok(());
        }
        bail!("Connection '{}' not found", site_id)
    }

    pub fn delete_imported_connection(&mut self, uuid: &uuid::Uuid) -> AnyhowResult<()> {
        if self.registry.connections.pull_imported.remove(uuid) {
            println!("Deleted imported connection '{uuid}'");
            return Ok(());
        };
        bail!("Imported pull connection with UUID {} not found", uuid)
    }

    pub fn clear(&mut self) {
        self.registry.connections.push.clear();
        self.registry.connections.pull.clear();
        self.clear_imported();
    }

    pub fn clear_imported(&mut self) {
        self.registry.connections.pull_imported.clear();
    }

    pub fn activate_legacy_pull(&self) -> AnyhowResult<()> {
        if !self.is_empty() {
            bail!("Cannot enable legacy pull mode since there are registered connections")
        }
        self.registry
            .legacy_pull_marker
            .create()
            .context("Failed to activate legacy pull mode")
    }
}

#[derive(Serialize, Deserialize, PartialEq, Eq, Debug, Clone, Default)]
struct RegisteredConnections {
    #[serde(default)]
    push: HashMap<site_spec::SiteID, TrustedConnectionWithRemote>,

    #[serde(default)]
    pull: HashMap<site_spec::SiteID, TrustedConnectionWithRemote>,

    #[serde(default)]
    pull_imported: std::collections::HashSet<TrustedConnection>,
}

impl JSONLoader for RegisteredConnections {}
impl JSONLoaderMissingSafe for RegisteredConnections {}

impl RegisteredConnections {
    fn register(
        &mut self,
        connection_mode: &ConnectionMode,
        site_id: &site_spec::SiteID,
        connection: TrustedConnectionWithRemote,
    ) {
        match connection_mode {
            ConnectionMode::Push => {
                self.pull.remove(site_id);
                self.push.insert(site_id.clone(), connection);
            }
            ConnectionMode::Pull => {
                self.push.remove(site_id);
                self.pull.insert(site_id.clone(), connection);
            }
        }
    }
}

#[derive(Serialize, Deserialize, Eq, Debug, Clone)]
pub struct TrustedConnectionWithRemote {
    #[serde(flatten)]
    pub trust: TrustedConnection,
    pub receiver_port: u16,
    /// What the site reported about agent updates when it registered this
    /// connection.
    #[serde(default)]
    pub agent_update_authorization: AgentUpdateAuthorization,
}

impl PartialEq for TrustedConnectionWithRemote {
    fn eq(&self, other: &Self) -> bool {
        self.trust == other.trust
    }
}

#[serde_with::serde_as]
#[derive(Serialize, Deserialize, Eq, Debug, Clone)]
#[serde(from = "TrustedConnectionDeserialized")]
pub struct TrustedConnection {
    #[serde_as(as = "DisplayFromStr")]
    pub uuid: uuid::Uuid,
    pub private_key: String,
    pub certificate: String,
    /// The site CAs trusted for this connection. During graceful SiteCA rotation this holds both
    /// the old and the new CA, so the agent keeps accepting the site while the CA is being
    /// swapped. See [`TrustedConnectionDeserialized`] for backward compatibility.
    pub root_certs: Vec<String>,
}

/// Intermediate representation used to deserialize [`TrustedConnection`] while staying
/// backward-compatible with registries written before graceful SiteCA rotation, which stored a
/// single `root_cert` string instead of the `root_certs` list.
#[serde_with::serde_as]
#[derive(Deserialize)]
struct TrustedConnectionDeserialized {
    #[serde_as(as = "DisplayFromStr")]
    uuid: uuid::Uuid,
    private_key: String,
    certificate: String,
    #[serde(default)]
    root_cert: Option<String>,
    #[serde(default)]
    root_certs: Vec<String>,
}

impl From<TrustedConnectionDeserialized> for TrustedConnection {
    fn from(deserialized: TrustedConnectionDeserialized) -> Self {
        let mut root_certs = deserialized.root_certs;
        // Fold a legacy single root certificate into the list of trusted CAs.
        if let Some(legacy_root_cert) = deserialized.root_cert {
            if !root_certs.contains(&legacy_root_cert) {
                root_certs.insert(0, legacy_root_cert);
            }
        }
        Self {
            uuid: deserialized.uuid,
            private_key: deserialized.private_key,
            certificate: deserialized.certificate,
            root_certs,
        }
    }
}

impl PartialEq for TrustedConnection {
    fn eq(&self, other: &Self) -> bool {
        self.uuid == other.uuid
    }
}

impl std::hash::Hash for TrustedConnection {
    fn hash<H: std::hash::Hasher>(&self, state: &mut H) {
        self.uuid.hash(state);
    }
}

impl std::borrow::Borrow<uuid::Uuid> for TrustedConnection {
    fn borrow(&self) -> &uuid::Uuid {
        &self.uuid
    }
}

impl TrustedConnection {
    pub fn tls_handshake_credentials(&self) -> AnyhowResult<certs::HandshakeCredentials<'_>> {
        Ok(certs::HandshakeCredentials {
            server_root_certs: self.root_certs.iter().map(String::as_str).collect(),
            client_identity: Some(self.identity()?),
        })
    }

    fn identity(&self) -> AnyhowResult<certs::TLSIdentity> {
        Ok(certs::TLSIdentity {
            cert_chain: vec![certs::rustls_certificate(&self.certificate)?],
            key_der: certs::rustls_private_key(&self.private_key)?,
        })
    }
}

#[derive(Debug, Clone)]
struct LegacyPullMarker(std::path::PathBuf);

impl LegacyPullMarker {
    fn new(path: impl AsRef<Path>) -> Self {
        Self(PathBuf::from(path.as_ref()))
    }

    fn exists(&self) -> bool {
        self.0.exists()
    }

    fn remove(&self) -> std::io::Result<()> {
        if !&self.exists() {
            return Ok(());
        }

        fs::remove_file(&self.0)
    }

    fn create(&self) -> std::io::Result<()> {
        fs::write(
            &self.0,
            "This file has been placed as a marker for cmk-agent-ctl\n\
            to allow unencrypted legacy agent pull mode.\n\
            It will be removed automatically on first successful agent registration.\n\
            You can remove it manually to disallow legacy mode, but note that\n\
            for regular operation you need to register the agent anyway.\n\
            \n\
            To secure the connection run `cmk-agent-ctl register`.\n",
        )
    }
}

#[derive(Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum ConnectionMode {
    /// `push-agent`
    #[serde(rename = "push-agent")]
    Push,
    /// `pull-agent`
    #[serde(rename = "pull-agent")]
    Pull,
}

impl fmt::Display for ConnectionMode {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        match &self {
            Self::Push => write!(f, "push-agent"),
            Self::Pull => write!(f, "pull-agent"),
        }
    }
}

/// Add the CAs that are not trusted yet, preserving the order of both inputs.
/// Returns whether any CA was added.
pub fn add_missing_root_certs(root_certs: &mut Vec<String>, additional: &[String]) -> bool {
    let mut added = false;
    for cert in additional {
        if !root_certs.contains(cert) {
            root_certs.push(cert.clone());
            added = true;
        }
    }
    added
}

fn mtime(path: &Path) -> AnyhowResult<Option<SystemTime>> {
    Ok(if path.exists() {
        Some(fs::metadata(path)?.modified()?)
    } else {
        None
    })
}

#[cfg(test)]
mod test_add_missing_root_certs {
    use super::*;

    #[test]
    fn test_add_missing_root_certs() {
        let mut root_certs = vec![String::from("site_ca")];
        assert!(add_missing_root_certs(
            &mut root_certs,
            &[String::from("site_ca"), String::from("upcoming_site_ca")],
        ));
        // the already trusted CA is not stored twice
        assert_eq!(root_certs, vec!["site_ca", "upcoming_site_ca"]);
        assert!(!add_missing_root_certs(
            &mut root_certs,
            &[String::from("site_ca")]
        ));
    }
}

#[cfg(test)]
mod test_trusted_connection_deserialization {
    use super::*;
    use std::str::FromStr;

    const UUID: &str = "2da53af5-5c06-4195-ab6f-668875710bec";

    #[test]
    fn test_legacy_single_root_cert() {
        let json = format!(
            r#"{{"uuid": "{UUID}", "private_key": "pk", "certificate": "cert", "root_cert": "legacy_ca"}}"#
        );
        let conn: TrustedConnection = serde_json::from_str(&json).unwrap();
        assert_eq!(conn.root_certs, vec![String::from("legacy_ca")]);
    }

    #[test]
    fn test_new_root_certs_list() {
        let json = format!(
            r#"{{"uuid": "{UUID}", "private_key": "pk", "certificate": "cert", "root_certs": ["ca_new", "ca_old"]}}"#
        );
        let conn: TrustedConnection = serde_json::from_str(&json).unwrap();
        assert_eq!(
            conn.root_certs,
            vec![String::from("ca_new"), String::from("ca_old")]
        );
    }

    #[test]
    fn test_legacy_folded_to_front() {
        // If both keys are present and the legacy cert is not already listed, it is folded in front.
        let json = format!(
            r#"{{"uuid": "{UUID}", "private_key": "pk", "certificate": "cert", "root_cert": "ca_legacy", "root_certs": ["ca_new"]}}"#
        );
        let conn: TrustedConnection = serde_json::from_str(&json).unwrap();
        assert_eq!(
            conn.root_certs,
            vec![String::from("ca_legacy"), String::from("ca_new")]
        );
    }

    #[test]
    fn test_legacy_already_present_is_not_duplicated() {
        // If the legacy cert is already in the list, the list is kept as-is (no duplication).
        let json = format!(
            r#"{{"uuid": "{UUID}", "private_key": "pk", "certificate": "cert", "root_cert": "ca_legacy", "root_certs": ["ca_new", "ca_legacy"]}}"#
        );
        let conn: TrustedConnection = serde_json::from_str(&json).unwrap();
        assert_eq!(
            conn.root_certs,
            vec![String::from("ca_new"), String::from("ca_legacy")]
        );
    }

    #[test]
    fn test_round_trip_serializes_root_certs() {
        let conn = TrustedConnection {
            uuid: uuid::Uuid::from_str(UUID).unwrap(),
            private_key: String::from("pk"),
            certificate: String::from("cert"),
            root_certs: vec![String::from("ca_a"), String::from("ca_b")],
        };
        let serialized = serde_json::to_string(&conn).unwrap();
        assert!(serialized.contains("root_certs"));
        assert!(!serialized.contains("\"root_cert\""));
        let deserialized: TrustedConnection = serde_json::from_str(&serialized).unwrap();
        assert_eq!(deserialized.root_certs, conn.root_certs);
    }

    #[test]
    fn test_flattened_within_connection_with_remote() {
        // TrustedConnection is flattened into TrustedConnectionWithRemote; ensure the
        // backward-compatible deserialization still applies through the flatten.
        let json = format!(
            r#"{{"uuid": "{UUID}", "private_key": "pk", "certificate": "cert", "root_cert": "legacy_ca", "receiver_port": 8000}}"#
        );
        let conn: TrustedConnectionWithRemote = serde_json::from_str(&json).unwrap();
        assert_eq!(conn.trust.root_certs, vec![String::from("legacy_ca")]);
        assert_eq!(conn.receiver_port, 8000);
    }

    /// CMK-41723 AC4
    #[test]
    fn test_connection_with_remote_keeps_the_answer_of_its_registration() {
        let conn = TrustedConnectionWithRemote {
            trust: TrustedConnection::from(UUID),
            receiver_port: 8000,
            agent_update_authorization: AgentUpdateAuthorization::CommunityEdition,
        };

        let reloaded: TrustedConnectionWithRemote =
            serde_json::from_str(&serde_json::to_string(&conn).unwrap()).unwrap();

        assert_eq!(
            reloaded.agent_update_authorization,
            AgentUpdateAuthorization::CommunityEdition
        );
    }
}

#[cfg(test)]
pub mod test_helpers {
    use crate::config::{
        ConnectionMode, Registry, TrustedConnection, TrustedConnectionWithRemote, WritableRegistry,
    };
    use crate::site_spec;
    use std::convert::From;
    use std::str::FromStr;

    pub struct TestRegistry {
        pub registry: Registry,
        _dir: Option<tempfile::TempDir>,
    }

    impl Drop for TestRegistry {
        fn drop(&mut self) {
            // We can manage to move the TempDir out (close() needs to) by replacing it with None.
            // drop(self._dir);
            self._dir.take().unwrap().close().unwrap();
        }
    }

    impl Default for TestRegistry {
        fn default() -> Self {
            Self::new()
        }
    }

    impl TestRegistry {
        pub fn new() -> Self {
            let test_dir = Some(tempfile::tempdir().unwrap());
            let registry = TestRegistry::create_registry(&test_dir);
            Self {
                registry,
                _dir: test_dir,
            }
        }

        pub fn create_registry(dir: &Option<tempfile::TempDir>) -> Registry {
            Registry::new(
                dir.as_ref()
                    .unwrap()
                    .path()
                    .join("registered_connections.json"),
            )
            .unwrap()
        }

        pub fn add_connection<T>(
            mut self,
            mode: &ConnectionMode,
            site_name: &str,
            uuid: T, //uuid::Uuid,
        ) -> Self
        where
            TrustedConnectionWithRemote: From<T>,
        {
            self.registry.connections.register(
                mode,
                &site_spec::SiteID::from_str(site_name).unwrap(),
                TrustedConnectionWithRemote::from(uuid),
            );

            self
        }
        pub fn add_imported_connection<T>(mut self, uuid: T) -> Self
        where
            TrustedConnection: From<T>,
        {
            self.registry
                .connections
                .pull_imported
                .insert(TrustedConnection::from(uuid));

            self
        }

        pub fn fill_registry(self) -> Self {
            self.add_connection(
                &ConnectionMode::Push,
                "server/push-site",
                trusted_connection_with_remote(),
            )
            .add_connection(
                &ConnectionMode::Pull,
                "server/pull-site",
                trusted_connection_with_remote(),
            )
            .add_imported_connection(trusted_connection())
        }

        /// Save the connections built so far, as a writer would.
        pub fn save(&self) {
            let mut writable = Registry::writable(self.registry.path()).unwrap();
            writable.registry.connections = self.registry.connections.clone();
            writable.save().unwrap();
        }

        /// The registry for a writer. One with connections is saved first, an
        /// empty one stays unsaved, as on a host that never registered.
        pub fn writable(&self) -> WritableRegistry {
            if !self.registry.is_empty() {
                self.save();
            }
            Registry::writable(self.registry.path()).unwrap()
        }
    }

    pub fn trusted_connection_with_remote() -> TrustedConnectionWithRemote {
        TrustedConnectionWithRemote::from(uuid::Uuid::new_v4())
    }

    pub fn trusted_connection() -> TrustedConnection {
        TrustedConnection::from(uuid::Uuid::new_v4())
    }

    impl From<uuid::Uuid> for TrustedConnection {
        fn from(u: uuid::Uuid) -> Self {
            Self {
                uuid: u,
                private_key: String::from("private_key"),
                certificate: String::from("certificate"),
                root_certs: vec![String::from("root_cert")],
            }
        }
    }

    impl From<&str> for TrustedConnection {
        fn from(s: &str) -> Self {
            Self::from(uuid::Uuid::from_str(s).unwrap())
        }
    }

    impl From<uuid::Uuid> for TrustedConnectionWithRemote {
        fn from(u: uuid::Uuid) -> Self {
            Self {
                trust: TrustedConnection::from(u),
                receiver_port: 8000,
                agent_update_authorization: Default::default(),
            }
        }
    }

    impl From<&str> for TrustedConnectionWithRemote {
        fn from(s: &str) -> Self {
            Self::from(uuid::Uuid::from_str(s).unwrap())
        }
    }
}

#[cfg(test)]
mod test_registration_config {
    use super::*;

    fn endpoint_opts() -> cli::RegistrationEndpointOpts {
        cli::RegistrationEndpointOpts {
            server_spec: site_spec::ServerSpec {
                server: String::from("server"),
                port: Some(8000),
            },
            site: String::from("site"),
            trust_server_cert: false,
            client_opts: cli::ClientOpts {
                detect_proxy: false,
            },
            reg_client_opts: cli::RegistrationClientOpts {
                validate_api_cert: false,
            },
        }
    }

    fn register_connection_opts() -> cli::RegisterConnectionOpts {
        cli::RegisterConnectionOpts {
            target: endpoint_opts(),
            auth: cli::RegisterAuthOpts {
                user: Some(String::from("user")),
                password: None,
                one_time_token: None,
            },
        }
    }

    fn register_new_connection_opts() -> cli::RegisterNewConnectionOpts {
        cli::RegisterNewConnectionOpts {
            target: endpoint_opts(),
            auth: cli::RegisterNewAuthOpts {
                user: String::from("user"),
                password: None,
            },
        }
    }

    fn runtime_config() -> RuntimeConfig {
        RuntimeConfig {
            allowed_ip: None,
            pull_port: None,
            detect_proxy: None,
            validate_api_cert: None,
            updater_registration: None,
        }
    }

    #[test]
    fn test_connection_config() {
        let connection_config = RegistrationConnectionConfig::from_register_opts(
            runtime_config(),
            register_connection_opts(),
        )
        .unwrap();
        assert_eq!(connection_config.site_id.server, "server");
        assert_eq!(connection_config.site_id.site, "site");
        assert_eq!(connection_config.receiver_port, 8000);
        assert_eq!(connection_config.username.as_deref(), Some("user"));
        assert!(connection_config.password.is_none());
        assert!(connection_config.one_time_token.is_none());
    }

    #[test]
    fn test_host_name_config() {
        assert_eq!(
            RegisterExistingConfig::new(
                runtime_config(),
                cli::RegisterOpts {
                    connection_opts: register_connection_opts(),
                    hostname: String::from("host_name"),
                    automatic_updates: false,
                },
            )
            .unwrap()
            .host_name,
            "host_name"
        );
    }

    #[test]
    fn test_automatic_agent_labels() {
        let agent_labels = RegisterNewConfig::new(
            RegistrationConnectionConfig::from_register_new_opts(
                runtime_config(),
                register_new_connection_opts(),
            )
            .unwrap(),
            types::AgentLabels::new(),
        )
        .unwrap()
        .agent_labels;

        let mut keys = agent_labels.keys().collect::<Vec<&String>>();
        keys.sort();
        assert_eq!(keys, ["cmk/hostname-simple", "cmk/os-family"]);
    }

    #[test]
    fn test_user_defined_labels() {
        let agent_labels = RegisterNewConfig::new(
            RegistrationConnectionConfig::from_register_new_opts(
                runtime_config(),
                register_new_connection_opts(),
            )
            .unwrap(),
            types::AgentLabels::from([
                (
                    String::from("cmk/hostname-simple"),
                    String::from("custom-name"),
                ),
                (String::from("a"), String::from("b")),
            ]),
        )
        .unwrap()
        .agent_labels;

        let mut keys = agent_labels.keys().collect::<Vec<&String>>();
        keys.sort();
        assert_eq!(keys, ["a", "cmk/hostname-simple", "cmk/os-family"]);
        assert_eq!(agent_labels["cmk/hostname-simple"], "custom-name");
        assert_eq!(agent_labels["a"], "b");
    }

    fn configured(updater_registration: UpdaterRegistration) -> RuntimeConfig {
        RuntimeConfig {
            updater_registration: Some(updater_registration),
            ..runtime_config()
        }
    }

    /// CMK-39588 AC2
    #[test]
    fn test_automatic_updates_override_the_configuration() {
        assert_eq!(
            configured(UpdaterRegistration::Manual).updater_registration(true),
            UpdaterRegistration::Overwrite
        );
    }

    /// CMK-39588 AC2
    #[test]
    fn test_without_automatic_updates_the_configuration_applies() {
        assert_eq!(
            configured(UpdaterRegistration::Keep).updater_registration(false),
            UpdaterRegistration::Keep
        );
    }
}

#[cfg(test)]
mod test_legacy_pull_marker {
    use super::*;

    fn legacy_pull_marker() -> LegacyPullMarker {
        LegacyPullMarker::new(tempfile::NamedTempFile::new().unwrap())
    }

    #[test]
    fn test_exists() {
        let lpm = legacy_pull_marker();
        assert!(!lpm.exists());
        lpm.create().unwrap();
        assert!(lpm.exists());
        lpm.remove().unwrap();
    }

    #[test]
    fn test_remove() {
        let lpm = legacy_pull_marker();
        assert!(lpm.remove().is_ok());
        lpm.create().unwrap();
        assert!(lpm.remove().is_ok());
        assert!(!lpm.exists());
    }

    #[test]
    fn test_create() {
        let lpm = legacy_pull_marker();
        lpm.create().unwrap();
        assert!(lpm.0.is_file());
        // clean up
        lpm.remove().unwrap();
    }
}

#[cfg(test)]
mod test_client_config {
    use super::*;

    #[test]
    fn test_defaults() {
        let client_config = ClientConfig::new(
            RuntimeConfig {
                allowed_ip: None,
                pull_port: None,
                detect_proxy: None,
                validate_api_cert: None,
                updater_registration: None,
            },
            cli::ClientOpts {
                detect_proxy: false,
            },
            None,
        );
        assert!(!client_config.use_proxy);
        assert!(!client_config.validate_api_cert);
    }

    #[test]
    fn test_from_runtime_config() {
        let client_config = ClientConfig::new(
            RuntimeConfig {
                allowed_ip: None,
                pull_port: None,
                detect_proxy: Some(true),
                validate_api_cert: Some(true),
                updater_registration: None,
            },
            cli::ClientOpts {
                detect_proxy: false,
            },
            Some(cli::RegistrationClientOpts {
                validate_api_cert: false,
            }),
        );
        assert!(client_config.use_proxy);
        assert!(client_config.validate_api_cert);
    }

    #[test]
    fn test_from_client_opts() {
        let client_config = ClientConfig::new(
            RuntimeConfig {
                allowed_ip: None,
                pull_port: None,
                detect_proxy: None,
                validate_api_cert: None,
                updater_registration: None,
            },
            cli::ClientOpts { detect_proxy: true },
            Some(cli::RegistrationClientOpts {
                validate_api_cert: true,
            }),
        );
        assert!(client_config.use_proxy);
        assert!(client_config.validate_api_cert);
    }
}

#[cfg(test)]
mod test_registry {
    use super::*;
    use crate::config::test_helpers::{
        trusted_connection, trusted_connection_with_remote, TestRegistry,
    };
    use std::convert::From;
    use std::str::FromStr;

    #[test]
    fn test_io() {
        let test_registry = TestRegistry::new().fill_registry();
        assert!(!test_registry.registry.path.exists());

        let reg = test_registry.writable();
        reg.save().unwrap();
        assert!(reg.path.exists());
        assert!(!reg.make_tmp_path_for_save().exists());
        #[cfg(unix)]
        assert_eq!(
            fs::metadata(&reg.path).unwrap().permissions().mode(),
            0o100600 // mode apparently returns the full file mode, not just the permission bits ...
        );

        let new_reg = Registry::from_file(&reg.path).unwrap();
        assert_eq!(reg.connections, new_reg.connections);
        assert_eq!(reg.path, new_reg.path);
        assert!(new_reg.last_reload.is_some());
    }

    /// CMK-42587 AC3
    #[cfg(unix)]
    #[test]
    fn test_a_leftover_temporary_file_does_not_widen_the_saved_registry() {
        let test_registry = TestRegistry::new();
        let registry = test_registry.writable();
        let tmp_path = registry.make_tmp_path_for_save();
        fs::write(&tmp_path, "").unwrap();
        fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o644)).unwrap();

        registry.save().unwrap();

        assert_eq!(
            fs::metadata(registry.path()).unwrap().permissions().mode() & 0o777,
            0o600
        );
    }

    /// CMK-42587 AC2
    #[test]
    fn test_two_writers_at_the_same_time_both_keep_their_connection() {
        let test_registry = TestRegistry::new();
        let path = test_registry.registry.path();
        let mut first = Registry::writable(path).unwrap();

        std::thread::scope(|scope| {
            let second = scope.spawn(|| {
                let mut second = Registry::writable(path).unwrap();
                second.register_connection(
                    &ConnectionMode::Pull,
                    &site_spec::SiteID::from_str("server/second-site").unwrap(),
                    trusted_connection_with_remote(),
                );
                second.save().unwrap();
            });
            // Lets the second writer reach the lock while the first holds it.
            std::thread::sleep(std::time::Duration::from_millis(200));
            first.register_connection(
                &ConnectionMode::Pull,
                &site_spec::SiteID::from_str("server/first-site").unwrap(),
                trusted_connection_with_remote(),
            );
            first.save().unwrap();
            drop(first);
            second.join().unwrap();
        });

        let saved = Registry::from_file(path).unwrap();
        assert!(saved
            .get_connection(&site_spec::SiteID::from_str("server/first-site").unwrap())
            .is_some());
        assert!(saved
            .get_connection(&site_spec::SiteID::from_str("server/second-site").unwrap())
            .is_some());
    }

    #[test]
    fn test_reload() {
        let test_registry = TestRegistry::new().fill_registry();
        test_registry.save();
        let mut reg = Registry::from_file(&test_registry.registry.path).unwrap();
        assert!(!reg.refresh().unwrap());

        let mtime_before_reload = reg.last_reload.unwrap();
        // let a mini-bit of time pass st. we actually get a new mtime
        std::thread::sleep(std::time::Duration::from_millis(10));
        fs::write(&reg.path, "{}").unwrap();
        assert!(reg.refresh().unwrap());
        assert!(!reg
            .last_reload
            .unwrap()
            .duration_since(mtime_before_reload)
            .unwrap()
            .is_zero());
    }

    #[test]
    fn test_new() {
        let reg = Registry::new(tempfile::NamedTempFile::new().unwrap().as_ref()).unwrap();
        assert!(reg.is_pull_empty() && reg.is_push_empty());
        assert!(reg.last_reload.is_none());
    }

    #[test]
    fn test_register_push_connection_new() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.register_connection(
            &ConnectionMode::Push,
            &site_spec::SiteID::from_str("new_server/new-site").unwrap(),
            trusted_connection_with_remote(),
        );
        assert!(reg.connections.push.len() == 2);
        assert!(reg.connections.pull.len() == 1);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_register_push_connection_from_pull() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.register_connection(
            &ConnectionMode::Push,
            &site_spec::SiteID::from_str("server/pull-site").unwrap(),
            trusted_connection_with_remote(),
        );
        assert!(reg.connections.push.len() == 2);
        assert!(reg.connections.pull.is_empty());
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_register_pull_connection_new() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.register_connection(
            &ConnectionMode::Pull,
            &site_spec::SiteID::from_str("new_server/new-site").unwrap(),
            trusted_connection_with_remote(),
        );
        assert!(reg.connections.push.len() == 1);
        assert!(reg.connections.pull.len() == 2);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_register_pull_connection_from_push() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.register_connection(
            &ConnectionMode::Pull,
            &site_spec::SiteID::from_str("server/push-site").unwrap(),
            trusted_connection_with_remote(),
        );
        assert!(reg.connections.push.is_empty());
        assert!(reg.connections.pull.len() == 2);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_register_imported_connection() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        let conn = trusted_connection();
        let uuid = conn.uuid;
        reg.register_imported_connection(conn);
        assert!(reg.connections.push.len() == 1);
        assert!(reg.connections.pull.len() == 1);
        assert!(reg.connections.pull_imported.len() == 2);
        assert!(reg.connections.pull_imported.contains(&uuid));
    }

    #[test]
    fn test_retrieve_standard_connection_by_uuid() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &test_registry.registry;
        let uuid_push = reg.get_push_connections().next().unwrap().1.trust.uuid;
        let uuid_pull = reg
            .get_standard_pull_connections()
            .next()
            .unwrap()
            .1
            .trust
            .uuid;
        let uuid_imported = reg.get_imported_pull_connections().next().unwrap().uuid;

        assert!(
            reg.retrieve_standard_connection_by_uuid(&uuid_push)
                == Some(site_spec::SiteID::from_str("server/push-site").unwrap())
        );
        assert!(
            reg.retrieve_standard_connection_by_uuid(&uuid_pull)
                == Some(site_spec::SiteID::from_str("server/pull-site").unwrap())
        );
        assert!(reg
            .retrieve_standard_connection_by_uuid(&uuid_imported)
            .is_none());
        assert!(reg
            .retrieve_standard_connection_by_uuid(&uuid::Uuid::new_v4())
            .is_none());
    }

    #[test]
    fn test_is_empty() {
        let mut test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.registry;
        assert!(!reg.is_empty());
        reg.connections.push.clear();
        assert!(!reg.is_empty());
        reg.connections.pull.clear();
        assert!(!reg.is_empty());
        reg.connections.pull_imported.clear();
        assert!(reg.is_empty());
    }

    #[test]
    fn test_pull_connections() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &test_registry.registry;
        let pull_conns: Vec<&TrustedConnection> = reg.get_pull_connections().collect();
        assert!(pull_conns.len() == 2);
        assert!(
            pull_conns[0]
                == &reg
                    .connections
                    .pull
                    .get(&site_spec::SiteID::from_str("server/pull-site").unwrap())
                    .unwrap()
                    .trust
        );
        assert!(reg.connections.pull_imported.contains(pull_conns[1]));
    }

    #[test]
    fn test_registered_site_ids() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &test_registry.registry;
        let mut reg_site_ids: Vec<String> = reg
            .get_registered_site_ids()
            .map(|s| s.to_string())
            .collect();
        reg_site_ids.sort_unstable();
        assert_eq!(reg_site_ids, vec!["server/pull-site", "server/push-site"]);
    }

    #[test]
    fn test_get_mutable() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        let pull_conn = reg
            .get_standard_pull_connections()
            .next()
            .unwrap()
            .1
            .clone();
        let push_conn = reg.get_push_connections().next().unwrap().1.clone();
        assert_eq!(
            reg.get_connection_as_mut(&site_spec::SiteID::from_str("server/pull-site").unwrap())
                .unwrap(),
            &pull_conn
        );
        assert_eq!(
            reg.get_connection_as_mut(&site_spec::SiteID::from_str("server/push-site").unwrap())
                .unwrap(),
            &push_conn
        );
        assert!(reg
            .get_connection_as_mut(&site_spec::SiteID::from_str("a/b").unwrap())
            .is_none());
    }

    #[test]
    fn test_delete_push() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        assert!(reg
            .delete_standard_connection(&site_spec::SiteID::from_str("server/push-site").unwrap())
            .is_ok());
        assert!(reg.connections.push.is_empty());
        assert!(reg.connections.pull.len() == 1);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_delete_pull() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        assert!(reg
            .delete_standard_connection(&site_spec::SiteID::from_str("server/pull-site").unwrap())
            .is_ok());
        assert!(reg.connections.push.len() == 1);
        assert!(reg.connections.pull.is_empty());
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_delete_missing() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        assert_eq!(
            format!(
                "{}",
                reg.delete_standard_connection(
                    &site_spec::SiteID::from_str("wiener_schnitzel/pommes").unwrap()
                )
                .unwrap_err()
            ),
            "Connection 'wiener_schnitzel/pommes' not found"
        );
        assert!(reg.connections.push.len() == 1);
        assert!(reg.connections.pull.len() == 1);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_delete_imported_connection_ok() {
        let uuid_first_imported = uuid::Uuid::new_v4();
        let uuid_second_imported = uuid::Uuid::new_v4();
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.registry.connections.pull_imported.clear();
        reg.register_imported_connection(TrustedConnection::from(uuid_first_imported));
        reg.register_imported_connection(TrustedConnection::from(uuid_second_imported));
        assert!(reg.delete_imported_connection(&uuid_first_imported).is_ok());
        assert!(reg.connections.pull_imported.len() == 1);
        assert!(reg
            .connections
            .pull_imported
            .contains(&uuid_second_imported));
    }

    #[test]
    fn test_delete_imported_connection_err() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        let uuid = uuid::Uuid::new_v4();
        assert_eq!(
            format!("{}", reg.delete_imported_connection(&uuid).unwrap_err()),
            format!("Imported pull connection with UUID {uuid} not found"),
        );
        assert!(reg.connections.push.len() == 1);
        assert!(reg.connections.pull.len() == 1);
        assert!(reg.connections.pull_imported.len() == 1);
    }

    #[test]
    fn test_clear() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.clear();
        assert!(reg.is_empty());
    }

    #[test]
    fn test_clear_imported() {
        let test_registry = TestRegistry::new().fill_registry();
        let reg = &mut test_registry.writable();
        reg.clear_imported();
        assert!(reg.is_imported_pull_empty());
        assert!(!reg.is_empty());
    }

    #[test]
    fn test_legacy_pull_marker_handling() {
        let test_registry = TestRegistry::new();
        let registry = &mut test_registry.writable();
        assert!(!registry.is_legacy_pull_active());
        assert!(registry.activate_legacy_pull().is_ok());
        assert!(registry.is_legacy_pull_active());
        registry.register_connection(
            &ConnectionMode::Push,
            &site_spec::SiteID::from_str("server/push-site").unwrap(),
            trusted_connection_with_remote(),
        );
        assert!(!registry.is_legacy_pull_active());
        assert!(registry.activate_legacy_pull().is_err());
        registry.save().unwrap();
        assert!(!registry.legacy_pull_marker.exists());
    }

    #[test]
    fn test_tmp_path_for_save() {
        assert_eq!(
            tmp_path_for_atomical_save(Path::new("/a/b/agent-update-state.json")),
            PathBuf::from("/a/b/agent-update-state.json.tmp")
        );

        let reg = Registry::new(PathBuf::from("/a/b/c.json")).unwrap();
        assert_ne!(reg.path(), reg.make_tmp_path_for_save());
        assert_eq!(reg.path().parent(), reg.make_tmp_path_for_save().parent());
        assert!(reg
            .make_tmp_path_for_save()
            .file_name()
            .unwrap()
            .to_str()
            .unwrap()
            .contains(reg.path().file_name().unwrap().to_str().unwrap()));
    }

    #[test]
    fn test_mode_serialization() {
        assert_eq!(
            serde_json::to_string(&ConnectionMode::Pull).unwrap(),
            "\"pull-agent\""
        );
        assert_eq!(
            serde_json::to_string(&ConnectionMode::Push).unwrap(),
            "\"push-agent\""
        );
        assert_eq!(
            serde_json::from_str::<ConnectionMode>("\"push-agent\"").unwrap(),
            ConnectionMode::Push
        );
        assert_eq!(
            serde_json::from_str::<ConnectionMode>("\"pull-agent\"").unwrap(),
            ConnectionMode::Pull
        );
    }

    #[test]
    fn test_connection_mode_display() {
        assert_eq!("pull-agent", format!("{}", ConnectionMode::Pull));
        assert_eq!("push-agent", format!("{}", ConnectionMode::Push));
    }
}
