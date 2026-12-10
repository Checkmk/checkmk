// Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

//! The artifacts of the updater model, their loading and saving, and the entry
//! point that works on them.
//!
//! See [`crate::updater`] for what the three artifacts are and how they relate.

use super::connection;
#[cfg(unix)]
use super::install;
use super::legacy_registration::LegacyRegistration;
#[cfg(windows)]
use super::platform::parse_key_value;
use super::section;
use super::source;
use super::verification;
use crate::agent_receiver_api;
use crate::agent_receiver_api::{ApiError, NoAgentUpdates};
use crate::config::{
    tmp_path_for_atomical_save, write_restricted, JSONLoader, JSONLoaderMissingSafe, Registry,
    TOMLLoader, UpdaterRegistration,
};
use crate::configuration::write_lock::WriteLock;
#[cfg(windows)]
use crate::constants;
use crate::environment::PathResolver;
use crate::modes::registration::AddedConnection;
use crate::site_spec::{self, SiteID};
use crate::types::AgentHash;
use anyhow::{anyhow, bail, Context, Error, Result as AnyhowResult};
use log::{log, Level};
use serde::{Deserialize, Serialize};
use serde_with::DisplayFromStr;
use std::fs;
use std::io;
use std::num::NonZeroU32;
use std::ops::ControlFlow;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use x509_parser::certificate::X509Certificate;

/// Fallback update interval, matching the default of the agent updater ruleset.
const DEFAULT_INTERVAL: u64 = 3600;

/// Shortest interval the daemon runs its cycle at: the finest step the ruleset
/// offers. Only a configuration edited by hand can ask for less.
const MIN_INTERVAL: Duration = Duration::from_secs(60);

const LOCK_ATTEMPTS: NonZeroU32 = NonZeroU32::new(10).unwrap();
const LOCK_RETRY_DELAY: Duration = Duration::from_secs(1);

/// Permissions of the state file: owner only, as for the connection registry.
/// The state carries the last error, which quotes paths and the site address.
/// Without effect on Windows, where the file inherits them from its directory.
const STATE_FILE_MODE: u32 = 0o600;

/// Permissions of a spooled agent package: nobody besides the controller and
/// its group gets to see it. Without effect on Windows, where the file inherits
/// them from its directory.
const PACKAGE_FILE_MODE: u32 = 0o640;

/// Longest last error reported to the site, in characters. The state file may
/// hold a longer one - the site only quotes it back in its deployment views.
const LAST_ERROR_MAX_LEN: usize = 512;

/// The file the Windows agent service installs from its update directory
/// (`kDefaultMsiFileName` in `agents/wnx`).
#[cfg(windows)]
const WINDOWS_UPDATE_FILE: &str = "check_mk_agent.msi";

fn default_activated() -> bool {
    true
}

fn default_interval() -> u64 {
    DEFAULT_INTERVAL
}

/// The updater configuration deployed by the bakery.
///
/// Every field has a default and unknown keys are ignored, so that a newer
/// Checkmk site can bake a configuration for an older controller.
#[derive(Deserialize, Debug, PartialEq, Eq)]
pub struct UpdaterConfig {
    /// Whether this host is supposed to update its agent automatically.
    #[serde(default = "default_activated")]
    pub activated: bool,

    /// Seconds between two update checks.
    #[serde(default = "default_interval")]
    pub interval: u64,

    /// PEM-encoded certificates whose signatures are accepted for an agent package. .
    #[serde(default)]
    pub signature_keys: Vec<String>,

    /// Where the privileged install step of this host listens.
    ///
    /// Linux only: the bakery writes it into the configuration of a package
    /// that ships the installer unit. Without it, the controller downloads no
    /// package.
    #[serde(default)]
    pub installer_socket: Option<PathBuf>,
}

impl TOMLLoader for UpdaterConfig {}

impl UpdaterConfig {
    /// Load the updater configuration from `path`.
    ///
    /// # Returns
    ///
    /// `None` if the file does not exist, which means that agent updates are
    /// not configured for this host.
    ///
    /// # Errors
    ///
    /// Returns an error if the file cannot be reached, read or parsed. A
    /// configuration the controller is not allowed to look at is not the same
    /// as a host without one, so only a `NotFound` counts as absent and every
    /// other error of the existence check is propagated.
    pub fn load_if_configured(path: &Path) -> AnyhowResult<Option<Self>> {
        if !path.try_exists().context(format!(
            "Failed to access the updater configuration at {path:?}"
        ))? {
            return Ok(None);
        }
        Ok(Some(<Self as TOMLLoader>::load(path).context(format!(
            "Failed to load the updater configuration from {path:?}"
        ))?))
    }
}

/// The connection the updater talks to its site over.
///
/// The updater has no site of its own: it reuses one of the controller's
/// registered connections, where the receiver authenticates this host by the
/// connection's client certificate. Recording which one was taken keeps the
/// choice stable across runs.
///
/// Only the UUID is recorded. The site it belongs to is whatever the registry
/// keys that connection under, looked up when it is needed - a stored site
/// could name a connection that is no longer there.
#[serde_with::serde_as]
#[derive(Serialize, Deserialize, Debug, PartialEq, Eq, Clone)]
pub struct UpdateSource {
    /// UUID of the source connection.
    #[serde_as(as = "DisplayFromStr")]
    pub uuid: uuid::Uuid,

    /// The statement of the site that ended the requests through the source.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub no_agent_updates: Option<NoAgentUpdates>,
}

/// Operational state of the updater, owned and written by the controller.
///
/// A missing state file is equivalent to the default state, so the first run on
/// a freshly installed host needs no bootstrapping.
#[serde_with::serde_as]
#[derive(Serialize, Deserialize, Debug, Default, PartialEq, Eq, Clone)]
pub struct UpdateState {
    /// The connection the updater uses. Absent until one was recorded.
    pub source: Option<UpdateSource>,

    /// Unix timestamp of the last check against the site.
    pub last_check: Option<u64>,

    /// Unix timestamp of the last completed agent installation.
    pub last_update: Option<u64>,

    /// When the daemon's next cycle is due. Kept across restarts.
    #[serde_as(as = "Option<serde_with::TimestampSeconds<i64>>")]
    pub next_check: Option<SystemTime>,

    /// Hash of a package whose installation has been triggered but whose
    /// outcome is not known yet. The installation restarts the controller, so
    /// the outcome can only be reconciled on a later run.
    pub pending_hash: Option<String>,

    /// Last error, reported back to the site on the next check.
    pub last_error: Option<String>,
}

impl JSONLoader for UpdateState {}
impl JSONLoaderMissingSafe for UpdateState {}

impl UpdateState {
    /// Write the state to `path` atomically.
    ///
    /// # Errors
    ///
    /// Returns an error if the state cannot be serialized, written or renamed.
    pub fn save(&self, path: &Path) -> AnyhowResult<()> {
        let tmp_path = tmp_path_for_atomical_save(path);
        write_restricted(
            &tmp_path,
            serde_json::to_string_pretty(self)?.as_bytes(),
            STATE_FILE_MODE,
        )
        .context(format!("Failed to write {tmp_path:?}"))?;
        fs::rename(&tmp_path, path).context(format!("Failed to move {tmp_path:?} to {path:?}"))
    }
}

/// Information about the installed agent package, written into the package by
/// the bakery.
///
/// The bakery writes two different artifacts, located by
/// [`crate::environment::PathResolver::agent_info_path`]:
///
/// * `agent_info.json` on Unix - JSON, carrying hash and platform.
/// * `checkmk.dat` on Windows - YAML, `hash: value` line
#[derive(Deserialize, Debug, PartialEq, Eq)]
pub struct AgentInfo {
    /// Hash of the baked agent package, as the site knows it.
    pub hash: AgentHash,

    /// Target platform of the package, for example "linux_deb".
    /// Constant on Windows, the artifact carries none.
    pub platform: String,
}

impl AgentInfo {
    /// Load the info of the installed agent package from `path`.
    ///
    /// # Errors
    ///
    /// If the file cannot be read or parsed.
    #[cfg(unix)]
    pub fn load(path: &Path) -> AnyhowResult<Self> {
        <Self as JSONLoader>::load(path)
            .context(format!("Failed to load the agent info from {path:?}"))
    }

    /// Load the info of the installed agent package from `path`.
    ///
    /// # Errors
    ///
    /// If the file cannot be read or carries no usable hash.
    #[cfg(windows)]
    pub fn load(path: &Path) -> AnyhowResult<Self> {
        let content = fs::read_to_string(path)
            .context(format!("Failed to read the agent info from {path:?}"))?;
        Ok(Self {
            hash: AgentHash::try_from(
                parse_key_value(&content)
                    .remove(AGENT_HASH_KEY)
                    .context(format!("No {AGENT_HASH_KEY:?} in {path:?}"))?,
            )
            .context(format!("Unusable {AGENT_HASH_KEY:?} in {path:?}"))?,
            platform: String::from(constants::WINDOWS_PLATFORM),
        })
    }
}

#[cfg(unix)]
impl JSONLoader for AgentInfo {}

/// Key of the agent hash in `checkmk.dat`.
#[cfg(windows)]
const AGENT_HASH_KEY: &str = "hash";

/// An agent package as the site delivered it, not verified yet.
///
/// Cannot be saved
#[derive(Debug)]
pub struct UpdatePackage {
    /// Hash the site named it by, and the name it is spooled under later.
    hash: AgentHash,

    /// Target platform of the package, which decides its file name extension.
    platform: String,

    /// The package itself.
    bytes: Vec<u8>,
}

/// Whether a fetch insists on a signature it can verify.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SignatureCheck {
    /// Refuse a package whose signature does not verify.
    Required,

    /// Take the package whatever its signature says. On Linux, the install
    /// step still verifies it.
    Skip,
}

impl SignatureCheck {
    /// How a package checked this way is named, wherever it is named: in the
    /// controller log and in the line the update mode prints.
    ///
    /// The spooled file carries no mark of what was checked about it, so these
    /// lines are the only record of it, and both must word it the same way.
    pub fn package_name(self, hash: &AgentHash) -> String {
        let checked = match self {
            Self::Required => "Verified",
            Self::Skip => "UNVERIFIED",
        };
        format!("{checked} agent package {hash}")
    }
}

impl UpdatePackage {
    /// Check the package against the signatures the site delivered with it and
    /// the local certificates.
    ///
    /// _Consumes_ the package: the unverified bytes of a semi-trusted site are
    /// gone afterwards, only the verified package remains.
    ///
    /// # Returns
    ///
    /// The same package as [`VerifiedPackage`].
    ///
    /// # Errors
    ///
    /// If none of `signatures` is a valid signature of the package under one of
    /// `local_certificates`.
    pub fn verify(
        self,
        signatures: &[agent_receiver_api::AgentSignature],
        local_certificates: &[X509Certificate],
    ) -> AnyhowResult<VerifiedPackage> {
        verification::verify(&self.bytes, signatures, local_certificates)?;
        Ok(VerifiedPackage(self))
    }

    /// Take the package as it is, with its signature never looked at.
    ///
    /// The one way to an [`UnverifiedPackage`], and nothing it yields can be
    /// passed where a [`VerifiedPackage`] is asked for. Private on purpose:
    /// only the [`SignatureCheck::Skip`] branch of [`Updater::fetch_update`],
    /// which `--skip-signatures` reaches, may call it.
    ///
    /// In future this API entry may be disabled, removed or limited.
    fn accept_unverified(self) -> UnverifiedPackage {
        log::warn!(
            "Not checking the signature of the agent package {}, as asked: \
             nothing vouches for it",
            self.hash
        );
        UnverifiedPackage(self)
    }
}

/// An agent package a signature of the site vouches for.
///
/// Reached only through [`UpdatePackage::verify`], so a function that asks for
/// one is asking for a package that was checked.
#[derive(Debug)]
pub struct VerifiedPackage(UpdatePackage);

impl VerifiedPackage {
    fn hash(&self) -> &AgentHash {
        &self.0.hash
    }

    /// Write the package to `dir`, as described at [`spool`], and report where
    /// it went.
    ///
    /// The spooled file carries no mark of what was checked about it, so that
    /// line is the only record of it.
    ///
    /// # Returns
    ///
    /// The path the package was written to.
    ///
    /// # Errors
    ///
    /// If no package format is known for the platform, or if the directory or
    /// the package cannot be written.
    pub fn save(&self, dir: &Path) -> AnyhowResult<PathBuf> {
        let path = spool(&self.0, dir)?;
        log::info!("Spooled: {self} at {path:?}, waiting for the agent service");
        Ok(path)
    }
}

/// An agent package nothing vouches for.
///
/// It can be spooled - `--skip-signatures` exists for that - but only by
/// [`UnverifiedPackage::save_unverified`], which no caller reaches by reflex
/// or by mistaking it for the checked one.
#[derive(Debug)]
pub struct UnverifiedPackage(UpdatePackage);

impl UnverifiedPackage {
    fn hash(&self) -> &AgentHash {
        &self.0.hash
    }

    /// Write the package to `dir`, as described at [`spool`], although nothing
    /// says the site it came from is the one it claims to come from, and report
    /// where it went.
    ///
    /// The line it writes is a warning, visible without `-v`: the only word
    /// anyone gets that a package nobody vouched for lies in the download
    /// directory.
    ///
    /// # Returns
    ///
    /// The path the package was written to.
    ///
    /// # Errors
    ///
    /// If no package format is known for the platform, or if the directory or
    /// the package cannot be written.
    pub fn save_unverified(&self, dir: &Path) -> AnyhowResult<PathBuf> {
        let path = spool(&self.0, dir)?;
        log::warn!("Spooled: {self} at {path:?}, not handed over");
        Ok(path)
    }
}

impl std::fmt::Display for VerifiedPackage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", SignatureCheck::Required.package_name(&self.0.hash))
    }
}

impl std::fmt::Display for UnverifiedPackage {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", SignatureCheck::Skip.package_name(&self.0.hash))
    }
}

/// Atomically write `package` to `dir` as `<hash>.<extension>`,
/// `dir` may be created if absent.
///
/// This is the point where bytes delivered by a semi-trusted site turn into a
/// file that the agent service of Windows will install. Private, and reached only
/// through [`VerifiedPackage::save`] or [`UnverifiedPackage::save_unverified`]:
/// the writing is the same, what differs is who may ask for it.
///
/// # Returns
///
/// The path the package was written to.
///
/// # Errors
///
/// If no package format is known for the platform, or if the directory or the
/// package cannot be written.
fn spool(package: &UpdatePackage, dir: &Path) -> AnyhowResult<PathBuf> {
    let path = dir.join(format!(
        "{}.{}",
        package.hash,
        package_extension(&package.platform)?
    ));
    fs::create_dir_all(dir).context(format!("Failed to create {dir:?}"))?;
    let tmp_path = tmp_path_for_atomical_save(&path);
    write_restricted(&tmp_path, &package.bytes, PACKAGE_FILE_MODE)
        .context(format!("Failed to write {tmp_path:?}"))?;
    fs::rename(&tmp_path, &path).context(format!("Failed to move {tmp_path:?} to {path:?}"))?;
    Ok(path)
}

/// File name extension of an agent package, by the platform the bakery names.
///
/// # Errors
///
/// If no package format is known for `platform`, which is what the controller
/// sees when the site offers a package it cannot install.
fn package_extension(platform: &str) -> AnyhowResult<&'static str> {
    match platform {
        "linux_deb" => Ok("deb"),
        "linux_rpm" => Ok("rpm"),
        "windows_msi" => Ok("msi"),
        other => bail!("No agent package format known for the platform {other:?}"),
    }
}

/// Refuse a package verification could not accept, before it is downloaded.
///
/// A pre-check, never an acceptance: [`UpdatePackage::verify`] stays the only
/// thing that passes a package.
///
/// # Arguments
///
/// * `offered` - the agent package the site has for this host
/// * `local_certificates` - the trust anchors this host could read
/// * `config_path` - the updater configuration the trust anchors come from,
///   named in the error so that an admin knows which file to look at
///
/// # Errors
///
/// If the site signed the package with nothing, if no configured signature key
/// is a certificate, or if the site signed with no certificate among those keys.
fn ensure_verifiable(
    offered: &agent_receiver_api::TargetAgent,
    local_certificates: &[X509Certificate],
    config_path: &Path,
) -> AnyhowResult<()> {
    if offered.signatures.is_empty() {
        bail!(
            "The site offers the agent package {} but has not signed it",
            offered.aghash
        );
    }
    if local_certificates.is_empty() {
        bail!(
            "No signature_keys entry of {config_path:?} is a certificate, so this host \
             cannot verify an agent package. Re-install the baked agent package."
        );
    }
    if !verification::any_certificate_is_trusted(&offered.signatures, local_certificates) {
        bail!(
            "The site signed the agent package {} with no certificate this host trusts",
            offered.aghash
        );
    }
    Ok(())
}

fn download_failed(target: &AgentHash, selected: &connection::UpdateConnection<'_>) -> String {
    format!(
        "Agent update download of {target} from {} failed",
        selected.site_id
    )
}

/// Why the updater can ask no site.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Obstacle {
    /// An artifact of the updater failed to load. Holds the error.
    NotOperational(String),

    NoSource,

    /// Holds the UUID of the update source, whose connection is no longer
    /// registered.
    SourceNotRegistered(uuid::Uuid),

    /// The site of the update source stated in an earlier run that it serves
    /// no agent updates.
    NoAgentUpdates {
        site_id: SiteID,
        reason: NoAgentUpdates,
    },
}

impl std::fmt::Display for Obstacle {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotOperational(error) => write!(f, "{error}"),
            Self::NoSource => f.write_str("no update source is recorded"),
            Self::SourceNotRegistered(uuid) => write!(
                f,
                "the connection {uuid} of the update source is no longer registered"
            ),
            Self::NoAgentUpdates { site_id, .. } => write!(
                f,
                "the site {site_id} of the update source serves no agent updates"
            ),
        }
    }
}

/// What the site answered a check with. Nothing was changed to learn it.
#[derive(Debug, PartialEq, Eq)]
pub enum CheckOutcome {
    NotPossible(Obstacle),

    /// The site has no agent package for this host.
    NoPackage,

    /// The site offers the package this host already runs.
    UpToDate(AgentHash),

    /// The site offers a package other than the installed one.
    UpdateAvailable {
        target: AgentHash,
        installed: AgentHash,
    },

    /// The site of the update source stated that it serves no agent updates.
    SourceUnavailable {
        site_id: SiteID,
        reason: NoAgentUpdates,
    },
}

/// What a fetch did. `D` is what became of a package that the site offers:
/// [`Spooled`] from [`Updater::fetch_update`], and on Linux [`Installation`]
/// from [`WritableUpdater::fetch_and_install`].
#[derive(Debug, PartialEq, Eq)]
pub enum FetchOutcome<D> {
    NotPossible(Obstacle),

    /// The site has no agent package for this host.
    NoPackage,

    /// The site offers the package this host already runs.
    UpToDate(AgentHash),

    /// The site offers a package other than the installed one.
    Due(D),

    /// The site of the update source stated that it serves no agent updates.
    SourceUnavailable {
        site_id: SiteID,
        reason: NoAgentUpdates,
    },

    /// The site no longer has the package it offered: it answered 409 to the
    /// download. The next status request names the package that replaced it.
    Superseded,
}

/// A package waiting in the download directory. `signature` says whether
/// anything vouched for it: the spooled file itself does not tell them apart,
/// so the run that produced it has to say so.
#[derive(Debug, PartialEq, Eq)]
pub struct Spooled {
    pub hash: AgentHash,
    pub path: PathBuf,
    pub signature: SignatureCheck,
}

/// What the privileged install step did with a package that the site offers.
#[cfg(unix)]
#[derive(Debug, PartialEq, Eq)]
pub enum Installation {
    /// The configuration names no installer socket, so this host has no
    /// privileged install step, and nothing was downloaded.
    NoInstaller(AgentHash),

    /// The install step accepted the package and ran the package manager.
    /// `result` is what it sent back, absent when the connection ended
    /// before.
    Installed {
        hash: AgentHash,
        result: Option<install::InstallResult>,
    },
}

/// What the site offers, as [`Updater::offered_update`] decided it.
///
/// Carries the package itself in the one case a fetch goes on, and which of the
/// two ways it ends without one this is - [`FetchOutcome`] names those for the
/// caller, this one keeps the package out of the public surface.
#[derive(Debug, PartialEq, Eq)]
enum OfferedUpdate<'a> {
    /// The site has no agent package for this host.
    NoPackage,

    /// The site offers the package this host already runs.
    UpToDate(AgentHash),

    /// The site offers a package other than the installed one: fetch it.
    Due(&'a agent_receiver_api::TargetAgent),
}

/// What the site answered a status request with, short of an error.
#[derive(Debug)]
pub enum UpdateAvailabilityStatus {
    Available(agent_receiver_api::UpdateStatusResponse),
    Unavailable(NoAgentUpdates),
}

/// What came of asking the update source for a status, short of an error.
pub enum SourceAnswer<'r> {
    NotPossible(Obstacle),

    /// The site of the update source stated that it serves no agent updates.
    Unavailable {
        site_id: SiteID,
        reason: NoAgentUpdates,
    },

    /// The site named the agent package it has for this host.
    Answered {
        connection: connection::UpdateConnection<'r>,
        status: agent_receiver_api::UpdateStatusResponse,
    },
}

/// What the site answered a download with, short of an error.
#[derive(Debug)]
enum PackageDownload {
    Started(agent_receiver_api::AgentPackageStream),

    /// The site stated that it serves no agent updates.
    Unavailable(NoAgentUpdates),

    /// The site no longer has the offered package: it answered 409.
    Superseded,
}

/// An [`Updater`] that holds `update.lock`, loaded after taking it.
///
/// All mutations to the underlying state happen through here.
/// It holds a lock so that writes are serialised between
/// a user-run command and the daemonised version.
pub struct WritableUpdater {
    updater: Updater,
    _serialisation_lock: WriteLock,
}

impl std::ops::Deref for WritableUpdater {
    type Target = Updater;

    fn deref(&self) -> &Updater {
        &self.updater
    }
}

/// Whether the install step got [`install::INSTALL`], so that the next run
/// settles what became of the package. A timeout counts: the step may still
/// finish.
#[cfg(unix)]
fn reached_the_installer(installed: &AnyhowResult<Option<install::InstallResult>>) -> bool {
    match installed {
        Ok(_) => true,
        Err(error) => error.is::<install::InstallTimeout>(),
    }
}

impl WritableUpdater {
    /// Note `hash` before the hand-over: installing it may end this process.
    pub fn store_pending_hash(&mut self, hash: &AgentHash) -> AnyhowResult<()> {
        self.updater.state.pending_hash = Some(hash.to_string());
        self.state.save(&self.state_path)
    }

    /// Fetch the package that `answer` offers and stream it to the privileged
    /// install step, TD 4.5.
    ///
    /// The step verifies the package against trust anchors the agent user
    /// cannot write and answers before it installs anything. Only an accepted
    /// package becomes the pending hash, and the step installs it only after
    /// the note is saved, because installing it may end this process.
    ///
    /// Blocks until the package manager has finished, and at most
    /// [`install::INSTALL_TIMEOUT`] for each read and each write on the
    /// installer socket.
    ///
    /// # Errors
    ///
    /// If the site offers a package this host could not verify, does not
    /// deliver it or sends it without its length, if the install step cannot
    /// be reached or refuses the package, or if the pending hash cannot be
    /// saved. An [`install::InstallTimeout`] if the step sends no result in
    /// time. The pending hash stays then, because the package manager may
    /// still be running.
    #[cfg(unix)]
    pub fn fetch_and_install(
        &mut self,
        answer: SourceAnswer<'_>,
        api: &impl agent_receiver_api::AgentUpdate,
        signature: SignatureCheck,
    ) -> AnyhowResult<FetchOutcome<Installation>> {
        let (connection, offered) = match self.due_update(&answer, signature)? {
            ControlFlow::Break(outcome) => return Ok(outcome),
            ControlFlow::Continue(due) => due,
        };
        let hash = offered.aghash.clone();
        let Some(socket) = self
            .loaded_config()
            .and_then(|config| config.installer_socket.clone())
        else {
            log::info!("No installer socket is configured, agent package {hash} is not downloaded");
            return Ok(FetchOutcome::Due(Installation::NoInstaller(hash)));
        };
        let mut download = match self.start_download(api, connection, offered)? {
            PackageDownload::Started(download) => download,
            PackageDownload::Unavailable(reason) => {
                return Ok(FetchOutcome::SourceUnavailable {
                    site_id: connection.site_id.clone(),
                    reason,
                })
            }
            PackageDownload::Superseded => return Ok(FetchOutcome::Superseded),
        };
        let request = install::InstallRequest {
            aghash: hash.clone(),
            platform: self.installed_agent()?.platform.clone(),
            size: download.size.with_context(|| {
                format!("The site sent agent package {hash} without its length")
            })?,
            signatures: offered.signatures.clone(),
        };
        // The bakery names the unit cmk-agent-ctl-installer@.service.
        log::info!(
            "Streaming agent package {hash} ({} bytes) from {} to the installer at {socket:?} \
             (run `journalctl -u 'cmk-agent-ctl-installer@*'` to see the installer's log)",
            request.size,
            connection.site_id
        );
        let verdict = install::transfer(
            &socket,
            &request,
            &mut download.body,
            install::INSTALL_TIMEOUT,
        )
        .with_context(|| {
            format!(
                "Streaming agent package {hash} from {} to the installer failed",
                connection.site_id
            )
        })?;
        drop(download);
        let accepted = match verdict {
            install::Verdict::Accepted(accepted) => accepted,
            install::Verdict::Refused(reason) => {
                bail!("The installer refused agent package {hash}: {reason}")
            }
        };
        self.store_pending_hash(&hash)?;
        let installed = accepted.install();
        if !reached_the_installer(&installed) {
            if let Err(clear_error) = self.clear_pending_hash() {
                log::warn!("Could not clear the pending installation: {clear_error:#}");
            }
        }
        Ok(FetchOutcome::Due(Installation::Installed {
            hash,
            result: installed?,
        }))
    }

    /// Settle the package handed over in an earlier run: the installed hash says
    /// whether its installation took effect, and a failure the install step
    /// reported gives the reason. With nothing pending, or nothing known about
    /// the installed agent, the state stays as it is.
    pub fn settle_pending_install(&mut self) -> AnyhowResult<()> {
        let Some(pending) = self.state.pending_hash.as_deref() else {
            return Ok(());
        };
        let Some(info) = &self.agent_info else {
            return Ok(());
        };
        if info.hash.as_str() == pending {
            self.record_applied_update()
        } else {
            #[cfg(unix)]
            let reported = self.reported_install_error(pending);
            // On Windows no install step reports a result.
            #[cfg(windows)]
            let reported = None;
            self.record_failed_install(reported)
        }
    }

    /// Record when the site last named the agent package it has for this host,
    /// TD(4.2). A site that serves no agent updates named none.
    pub fn record_answer(&mut self, answer: &SourceAnswer<'_>) -> AnyhowResult<()> {
        if !matches!(answer, SourceAnswer::Answered { .. }) {
            return Ok(());
        }
        self.updater.state.last_check =
            Some(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs());
        self.state.save(&self.state_path)
    }

    /// The pending package runs: record when, and drop the error that preceded it.
    fn record_applied_update(&mut self) -> AnyhowResult<()> {
        self.updater.state.last_update =
            Some(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs());
        self.updater.state.pending_hash = None;
        self.updater.state.last_error = None;
        self.state.save(&self.state_path)
    }

    /// The pending package does not run: record that its installation failed.
    fn record_failed_install(&mut self, reported: Option<String>) -> AnyhowResult<()> {
        let pending = self.state.pending_hash.as_deref().unwrap_or("unknown");
        let error = match reported {
            Some(reported) => {
                format!("The installation of agent package {pending} failed: {reported}")
            }
            None => format!(
                "The installation of agent package {} did not take effect, the installed agent is {}",
                pending,
                self.agent_info
                    .as_ref()
                    .map_or("unknown", |info| info.hash.as_str())
            ),
        };
        log::warn!("{error}");
        self.updater.state.last_error = Some(error);
        self.updater.state.pending_hash = None;
        self.state.save(&self.state_path)
    }

    /// The error the install step reported for `pending`, if it reported a
    /// failure of that package. An absent or unreadable report is no reason.
    #[cfg(unix)]
    fn reported_install_error(&self, pending: &str) -> Option<String> {
        let result: super::install::InstallResult =
            serde_json::from_slice(&fs::read(&self.install_result_path).ok()?).ok()?;
        if result.aghash.as_str() != pending || result.success {
            return None;
        }
        result.error
    }

    /// The site of the source stated that it serves no agent updates. No more
    /// requests go through it.
    pub fn record_source_unavailable(&mut self, reason: NoAgentUpdates) -> AnyhowResult<()> {
        let Some(source) = self.updater.state.source.as_mut() else {
            return Ok(());
        };
        if source.no_agent_updates.is_some() {
            return Ok(());
        }
        source.no_agent_updates = Some(reason);
        log::warn!(
            "The site of the update source serves no agent updates, connection {} gets no more update requests",
            source.uuid
        );
        self.state.save(&self.state_path)
    }

    /// Keep `err` with its causes for the next status request to report.
    pub fn record_error(&mut self, err: &Error) -> AnyhowResult<()> {
        self.updater.state.last_error = Some(format!("{err:#}"));
        self.state.save(&self.state_path)
    }

    /// The cycle ended with nothing left to do, so there is no error to report.
    pub fn clear_last_error(&mut self) -> AnyhowResult<()> {
        if self.updater.state.last_error.take().is_none() {
            return Ok(());
        }
        self.state.save(&self.state_path)
    }

    /// The hand-over did not happen, so nothing waits for installation.
    pub fn clear_pending_hash(&mut self) -> AnyhowResult<()> {
        self.updater.state.pending_hash = None;
        self.state.save(&self.state_path)
    }

    pub fn record_next_check(&mut self, due: SystemTime) -> AnyhowResult<()> {
        self.updater.state.next_check = Some(due);
        self.state.save(&self.state_path)
    }

    /// Prove the registration of the Python agent updater to the sites of its
    /// candidate connections in turn, on a host without an update source.
    /// The first connection whose site accepts the proof becomes the update
    /// source.
    ///
    /// # Returns
    ///
    /// The new source, or `None` when there is nothing to migrate.
    ///
    /// # Errors
    ///
    /// If the state file of the Python updater fails to load, if no connection
    /// is a candidate, or if no site accepts the proof.
    pub fn migrate(
        &mut self,
        registry: &Registry,
        api: &(impl agent_receiver_api::AgentUpdate + agent_receiver_api::RegistrationStatusV2),
    ) -> AnyhowResult<Option<UpdateSource>> {
        if !self.artifacts_loaded() || self.has_source(registry) {
            return Ok(None);
        }
        let Some(registration) = LegacyRegistration::load(&self.python_updater_state_path)? else {
            return Ok(None);
        };
        let mut failures = Vec::new();
        for selected in connection::migration_candidates(registry, &registration, api)? {
            if let Err(error) = self.prove(api, &selected, &registration) {
                failures.push(format!("{error:#}"));
                continue;
            }
            let source = UpdateSource {
                uuid: selected.connection.trust.uuid,
                no_agent_updates: None,
            };
            log::info!(
                "Migrated the registration of the Python agent updater to {}, connection {} \
                 is the update source",
                selected.site_id,
                source.uuid
            );
            self.updater.state.source = Some(source.clone());
            self.state.save(&self.state_path)?;
            return Ok(Some(source));
        }
        bail!("Could not migrate {registration}: {}", failures.join("; "))
    }
}

/// The update configuration, as this run found it.
#[derive(Debug)]
enum ConfigLoadOutcome {
    /// No file: agent updates are not configured for this host.
    Absent,

    /// A file that failed to load.
    Broken(Error),

    Loaded(UpdaterConfig),
}

/// The three updater artifacts of this host, loaded together.
///
/// Fields are private: what is missing or broken is only observable through
/// [`Updater::is_configured`], [`Updater::is_operational`] and
/// [`Updater::summary`].
pub struct Updater {
    config: ConfigLoadOutcome,
    state: UpdateState,
    agent_info: Option<AgentInfo>,
    load_error: Option<Error>,

    /// Where the configuration was read from. Kept for the messages that send
    /// an admin to the file, rather than to the agent updater rule of the site.
    config_path: PathBuf,

    /// Where the state was read from, and where it is written back.
    state_path: PathBuf,

    /// Where a verified package is spooled for the agent service of Windows.
    /// On Linux, packages are streamed to the install step instead.
    package_dir: PathBuf,

    /// Where the privileged install step reports how the installation went.
    #[cfg(unix)]
    install_result_path: PathBuf,

    /// Where the Python agent updater keeps the registration that the
    /// migration proves.
    python_updater_state_path: PathBuf,
}

impl Updater {
    pub fn new(paths: &PathResolver) -> Self {
        let mut load_error = None;
        let config = match UpdaterConfig::load_if_configured(&paths.updater_config_path) {
            Ok(None) => ConfigLoadOutcome::Absent,
            Ok(Some(config)) => ConfigLoadOutcome::Loaded(config),
            Err(error) => {
                log::warn!("Continuing without updater configuration: {error:#}");
                ConfigLoadOutcome::Broken(error)
            }
        };
        if !paths.updater_state_path.exists() {
            log::info!(
                "No updater state at {:?}, starting from the default state",
                paths.updater_state_path
            );
        }
        // Unparsable state means a broken controller: non-operational by design.
        let state = Self::load_or_log(
            "updater state",
            Level::Warn,
            UpdateState::load_missing_safe(&paths.updater_state_path).context(format!(
                "Failed to load the updater state from {:?}",
                paths.updater_state_path
            )),
            &mut load_error,
        )
        .unwrap_or_default();
        let agent_info = Self::load_or_log(
            "agent info",
            Level::Info,
            AgentInfo::load(&paths.agent_info_path),
            &mut load_error,
        );

        Self {
            config,
            state,
            agent_info,
            load_error,
            config_path: paths.updater_config_path.clone(),
            state_path: paths.updater_state_path.clone(),
            package_dir: paths.updater_package_dir.clone(),
            #[cfg(unix)]
            install_result_path: paths.install_result_path.clone(),
            python_updater_state_path: paths.python_updater_state_path.clone(),
        }
    }

    /// Bring the update source in line with the registered connections, after
    /// a run that changed them (TD 4.4).
    ///
    /// `update.lock` is taken only when the source changes. A run that changes
    /// nothing doesn't wait for an update cycle that holds the lock, and doesn't
    /// create the download directory.
    ///
    /// # Arguments
    ///
    /// * `added_connections` - the connections this run registered, in order
    /// * `updater_registration` - the Registration option of this run
    /// * `registry` - the registry as the run left it
    ///
    /// # Errors
    ///
    /// If the lock can't be taken or the state can't be written.
    pub fn determine_source(
        paths: &PathResolver,
        added_connections: &[AddedConnection],
        updater_registration: &UpdaterRegistration,
        registry: &Registry,
    ) -> AnyhowResult<()> {
        for connection in added_connections {
            source::report(connection, updater_registration, registry);
        }
        let reconciled = |recorded: Option<&UpdateSource>| {
            source::determine_update_source(
                recorded,
                added_connections,
                updater_registration,
                registry,
            )
        };
        let recorded = UpdateState::load_missing_safe(&paths.updater_state_path)
            .ok()
            .and_then(|state| state.source);
        if reconciled(recorded.as_ref()) == recorded {
            return Ok(());
        }
        // The state may have changed until the lock was taken, so decide again.
        let mut updater = Self::writable(paths)?;
        let source = reconciled(updater.state.source.as_ref());
        if source == updater.state.source {
            return Ok(());
        }
        log::info!(
            "Update source: {:?}, before: {:?}",
            source,
            updater.state.source
        );
        updater.updater.state.source = source;
        // Without a source no cycle runs, so nothing else would drop the error of the earlier one.
        updater.updater.state.last_error = None;
        updater.state.save(&updater.state_path)
    }

    /// Take `update.lock`, then load: the state is read only once no other
    /// process can change it.
    pub fn writable(paths: &PathResolver) -> AnyhowResult<WritableUpdater> {
        fs::create_dir_all(&paths.updater_package_dir)?;
        let lock = WriteLock::acquire(
            &paths.updater_package_dir.join("update.lock"),
            LOCK_ATTEMPTS,
            LOCK_RETRY_DELAY,
        )?;
        Ok(WritableUpdater {
            updater: Self::new(paths),
            _serialisation_lock: lock,
        })
    }

    /// Keeps the *first* error: the artifacts fail independently, so the first
    /// one is simply the stable choice for a line to diff across hosts.
    fn load_or_log<T>(
        what: &str,
        level: Level,
        result: AnyhowResult<T>,
        load_error: &mut Option<Error>,
    ) -> Option<T> {
        match result {
            Ok(value) => Some(value),
            Err(error) => {
                log!(level, "Continuing without {what}: {error:#}");
                load_error.get_or_insert(error);
                None
            }
        }
    }

    /// One-liner for logging/tracing.
    pub fn summary(&self) -> String {
        format!(
            "operational: {}{}, config '{}', state {:?}, agent hash '{}'",
            self.is_operational(),
            self.load_error
                .as_ref()
                .map_or_else(String::new, |error| format!(", error '{error:#}'")),
            match &self.config {
                ConfigLoadOutcome::Absent => String::from("not configured"),
                ConfigLoadOutcome::Broken(error) => format!("broken: {error:#}"),
                ConfigLoadOutcome::Loaded(config) => format!(
                    "activated: {}, interval {}, signature keys: {}",
                    config.activated,
                    config.interval,
                    config.signature_keys.len()
                ),
            },
            self.state,
            self.agent_info
                .as_ref()
                .map_or("unknown", |info| info.hash.as_str())
        )
    }

    /// Whether the three artifacts of this host loaded.
    ///
    /// What the updater needs before it does anything at all. It says nothing
    /// about the content of the configuration, so a run that verifies no
    /// signature - and the migration of the Python registration, which
    /// installs nothing - needs no more than this.
    fn artifacts_loaded(&self) -> bool {
        self.load_error.is_none() && self.loaded_config().is_some() && self.agent_info.is_some()
    }

    /// In some cases Updater can't work, for example, when agent hash is unknown
    /// or config file is absent/broken
    ///
    /// True even when the config has `activated = false`: by design.
    ///
    /// False without a signature key: such a configuration accepts no agent
    /// package, so the host installs nothing a site offers. Only
    /// `--skip-signatures` gets past it, because it asks for a package nobody
    /// has to vouch for.
    pub fn is_operational(&self) -> bool {
        self.artifacts_loaded() && !self.signature_keys().is_empty()
    }

    /// Whether agent updates are configured for this host.
    ///
    /// # Errors
    ///
    /// If a configuration is deployed but failed to load.
    pub fn is_configured(&self) -> AnyhowResult<bool> {
        match &self.config {
            ConfigLoadOutcome::Absent => Ok(false),
            ConfigLoadOutcome::Broken(error) => Err(anyhow!("{error:#}")),
            ConfigLoadOutcome::Loaded(_) => Ok(true),
        }
    }

    /// The configuration, if it loaded.
    fn loaded_config(&self) -> Option<&UpdaterConfig> {
        match &self.config {
            ConfigLoadOutcome::Loaded(config) => Some(config),
            ConfigLoadOutcome::Absent | ConfigLoadOutcome::Broken(_) => None,
        }
    }

    /// Whether this host is supposed to update its agent automatically.
    ///
    /// False when no updater configuration is deployed at all.
    fn is_activated(&self) -> bool {
        self.loaded_config().is_some_and(|config| config.activated)
    }

    /// Time between two cycles of the daemon, the default without a loaded
    /// configuration, and never less than [`MIN_INTERVAL`].
    pub fn interval(&self) -> Duration {
        Duration::from_secs(
            self.loaded_config()
                .map_or(DEFAULT_INTERVAL, |config| config.interval),
        )
        .max(MIN_INTERVAL)
    }

    pub fn next_check(&self) -> Option<SystemTime> {
        self.state.next_check
    }

    pub fn has_pending_install(&self) -> bool {
        self.state.pending_hash.is_some()
    }

    /// Integrated updater main action.
    ///
    /// # Returns
    ///
    /// `true` when the updater is in a position to contact a site:
    /// operational, activated, and a connection was selected or the
    /// registration of the Python updater awaits its migration.
    pub fn handle_update_cycle(&self, registry: &Registry) -> bool {
        if !self.is_activated() {
            log::info!("Skipping the agent update: automatic agent updates are deactivated");
            return false;
        }
        let selected = match self.find_update_connection(registry, SignatureCheck::Required) {
            Ok(selected) => selected,
            Err(obstacle) => {
                log::info!("No agent update is possible: {obstacle}");
                return self.awaits_migration(registry);
            }
        };
        log::info!(
            "Using the {} connection to {}, the recorded update source: the site \
             authenticates this host by the client certificate of {}, so the updater \
             needs neither a registration nor a secret of its own",
            selected.mode,
            selected.site_id,
            selected.connection.trust.uuid
        );
        true
    }

    /// A host without an update source whose Python updater was registered.
    /// A state file that fails to load counts as well, so that the cycle
    /// records why.
    fn awaits_migration(&self, registry: &Registry) -> bool {
        self.artifacts_loaded()
            && !self.has_source(registry)
            && !matches!(
                LegacyRegistration::load(&self.python_updater_state_path),
                Ok(None)
            )
    }

    fn has_source(&self, registry: &Registry) -> bool {
        self.state
            .source
            .as_ref()
            .is_some_and(|source| connection::select(registry, source.uuid).is_some())
    }

    /// Ask the site which agent package it has for this host.
    ///
    /// Reports only: nothing is downloaded, and no artifact of the updater is
    /// written - the state keeps the schedule of the automatic check, which a
    /// check made by hand must not shift.
    ///
    /// Deactivated automatic updates do not stand in the way. They say what the
    /// controller may do on its own, not what the site may be asked.
    ///
    /// # Errors
    ///
    /// If the site cannot be reached or does not answer with a status this
    /// controller can parse.
    pub fn check(
        &self,
        registry: &Registry,
        api: &impl agent_receiver_api::AgentUpdate,
    ) -> AnyhowResult<CheckOutcome> {
        let status = match self.ask_update_source(registry, api, SignatureCheck::Required)? {
            SourceAnswer::NotPossible(obstacle) => return Ok(CheckOutcome::NotPossible(obstacle)),
            SourceAnswer::Unavailable { site_id, reason } => {
                return Ok(CheckOutcome::SourceUnavailable { site_id, reason })
            }
            SourceAnswer::Answered { status, .. } => status,
        };
        let Some(target) = status.target_agent.map(|offered| offered.aghash) else {
            return Ok(CheckOutcome::NoPackage);
        };
        let installed = self
            .agent_info
            .as_ref()
            .context("Cannot check for an agent update without the info of the installed agent")?
            .hash
            .clone();
        Ok(if target == installed {
            CheckOutcome::UpToDate(target)
        } else {
            CheckOutcome::UpdateAvailable { target, installed }
        })
    }

    /// Ask the site of the update source which agent package it has for this
    /// host.
    ///
    /// Writes nothing: the update cycle records the answer with
    /// [`WritableUpdater::record_answer`].
    ///
    /// # Arguments
    ///
    /// * `registry` - the registered connections of this host
    /// * `api` - the receiver API to ask through
    /// * `signature` - what this run asks of the package's signature, which
    ///   [`Updater::find_update_connection`] decides the obstacles by
    ///
    /// # Errors
    ///
    /// If the site cannot be reached or does not answer with a status this
    /// controller can parse.
    pub fn ask_update_source<'r>(
        &self,
        registry: &'r Registry,
        api: &impl agent_receiver_api::AgentUpdate,
        signature: SignatureCheck,
    ) -> AnyhowResult<SourceAnswer<'r>> {
        let connection = match self.find_update_connection(registry, signature) {
            Ok(connection) => connection,
            Err(obstacle) => return Ok(SourceAnswer::NotPossible(obstacle)),
        };
        Ok(match self.request_update_status(api, &connection)? {
            UpdateAvailabilityStatus::Available(status) => {
                SourceAnswer::Answered { connection, status }
            }
            UpdateAvailabilityStatus::Unavailable(reason) => SourceAnswer::Unavailable {
                site_id: connection.site_id.clone(),
                reason,
            },
        })
    }

    /// The package that `answer` offers and this host takes, or the outcome
    /// that ends the update before a download.
    ///
    /// Under [`SignatureCheck::Required`], a package that no trust anchor
    /// could verify is refused here, before it is downloaded.
    ///
    /// # Errors
    ///
    /// If the site offers a package this host could not verify, or if nothing
    /// is known about the installed agent.
    fn due_update<'a, 'r, D>(
        &self,
        answer: &'a SourceAnswer<'r>,
        signature: SignatureCheck,
    ) -> AnyhowResult<
        ControlFlow<
            FetchOutcome<D>,
            (
                &'a connection::UpdateConnection<'r>,
                &'a agent_receiver_api::TargetAgent,
            ),
        >,
    > {
        let (connection, status) = match answer {
            SourceAnswer::NotPossible(obstacle) => {
                return Ok(ControlFlow::Break(FetchOutcome::NotPossible(
                    obstacle.clone(),
                )))
            }
            SourceAnswer::Unavailable { site_id, reason } => {
                return Ok(ControlFlow::Break(FetchOutcome::SourceUnavailable {
                    site_id: site_id.clone(),
                    reason: *reason,
                }))
            }
            SourceAnswer::Answered { connection, status } => (connection, status),
        };
        let offered = match self.offered_update(status)? {
            OfferedUpdate::NoPackage => return Ok(ControlFlow::Break(FetchOutcome::NoPackage)),
            OfferedUpdate::UpToDate(installed) => {
                return Ok(ControlFlow::Break(FetchOutcome::UpToDate(installed)))
            }
            OfferedUpdate::Due(offered) => offered,
        };
        if signature == SignatureCheck::Required {
            ensure_verifiable(
                offered,
                &verification::certificates(&self.signature_key_blocks()),
                &self.config_path,
            )?;
        }
        Ok(ControlFlow::Continue((connection, offered)))
    }

    /// Fetch the package that `answer` offers and spool it, for the update
    /// mechanism of the Windows agent.
    ///
    /// The steps of an update after the status request: refuse what could not
    /// be verified anyway, download the rest, and write it out once its
    /// signature has been checked. Handing the spooled package over is not
    /// part of it.
    ///
    /// The package is the only thing written: recording the outcome in the
    /// updater state is left to the cycle that calls this.
    ///
    /// With [`SignatureCheck::Skip`] both the pre-check and the verification
    /// are left out, and a package nothing vouches for is spooled. Only
    /// `--skip-signatures` asks for that.
    ///
    /// # Errors
    ///
    /// If the site offers a package this host could not verify, does not
    /// deliver the package it offered, delivers one that fails verification,
    /// or if the package cannot be spooled.
    pub fn fetch_update(
        &self,
        answer: SourceAnswer<'_>,
        api: &impl agent_receiver_api::AgentUpdate,
        signature: SignatureCheck,
    ) -> AnyhowResult<FetchOutcome<Spooled>> {
        let (connection, offered) = match self.due_update(&answer, signature)? {
            ControlFlow::Break(outcome) => return Ok(outcome),
            ControlFlow::Continue(due) => due,
        };
        let package = match self.start_download(api, connection, offered)? {
            PackageDownload::Started(download) => {
                self.read_package(download, connection, offered)?
            }
            PackageDownload::Unavailable(reason) => {
                return Ok(FetchOutcome::SourceUnavailable {
                    site_id: connection.site_id.clone(),
                    reason,
                })
            }
            PackageDownload::Superseded => return Ok(FetchOutcome::Superseded),
        };
        // The PEM blocks are kept alive here: the parsed certificates borrow
        // the DER they decode to.
        let blocks = self.signature_key_blocks();
        let local_certificates = verification::certificates(&blocks);
        let (hash, path) = match signature {
            SignatureCheck::Required => {
                let package = package.verify(&offered.signatures, &local_certificates)?;
                (package.hash().clone(), package.save(&self.package_dir)?)
            }
            SignatureCheck::Skip => {
                let package = package.accept_unverified();
                (
                    package.hash().clone(),
                    package.save_unverified(&self.package_dir)?,
                )
            }
        };
        Ok(FetchOutcome::Due(Spooled {
            hash,
            path,
            signature,
        }))
    }

    /// Hand a spooled package to the update mechanism of the Windows agent.
    ///
    /// The agent service watches its update directory, which is the download
    /// directory, for [`WINDOWS_UPDATE_FILE`] and installs it with msiexec
    /// (`CheckForUpdateFile` in `agents/wnx`). The rename stays within one
    /// directory and is atomic, so the service never sees a partial file.
    ///
    /// # Returns
    ///
    /// Where the package now waits for the agent service.
    ///
    /// # Errors
    ///
    /// If the package cannot be renamed, for example while the service still
    /// holds an earlier one.
    #[cfg(windows)]
    pub fn hand_over_msi(&self, package: &Path) -> AnyhowResult<PathBuf> {
        let target = self.package_dir.join(WINDOWS_UPDATE_FILE);
        fs::rename(package, &target)
            .context(format!("Failed to move {package:?} to {target:?}"))?;
        log::info!("Handed {package:?} to the Windows agent service as {target:?}");
        Ok(target)
    }

    /// The connection to run an update over, if the updater may run at all.
    ///
    /// The updater reuses the controller's registration. It talks to the site
    /// of the recorded update source over that connection's mTLS channel, where
    /// the receiver authenticates the host by the client certificate and
    /// resolves its UUID to a host name.
    ///
    /// # Arguments
    ///
    /// * `registry` - the registered connections of this host
    /// * `signature` - what this run asks of the package's signature. A run
    ///   that insists on one needs a signature key to check it against;
    ///   `--skip-signatures` asks for no check, so the key may be missing.
    ///
    /// # Errors
    ///
    /// The [`Obstacle`] that keeps the updater from asking a site. Whether
    /// automatic updates are activated is none of its business - that governs
    /// the automatic cycle, not what an operator may ask for by hand.
    fn find_update_connection<'a>(
        &self,
        registry: &'a Registry,
        signature: SignatureCheck,
    ) -> Result<connection::UpdateConnection<'a>, Obstacle> {
        let usable = match signature {
            SignatureCheck::Required => self.is_operational(),
            SignatureCheck::Skip => self.artifacts_loaded(),
        };
        if !usable {
            return Err(Obstacle::NotOperational(self.not_operational_reason()));
        }
        let Some(source) = &self.state.source else {
            return Err(Obstacle::NoSource);
        };
        let Some(selected) = connection::select(registry, source.uuid) else {
            return Err(Obstacle::SourceNotRegistered(source.uuid));
        };
        match source.no_agent_updates {
            Some(reason) => Err(Obstacle::NoAgentUpdates {
                site_id: selected.site_id.clone(),
                reason,
            }),
            None => Ok(selected),
        }
    }

    fn not_operational_reason(&self) -> String {
        if let Some(error) = &self.load_error {
            return format!("{error:#}");
        }
        match &self.config {
            ConfigLoadOutcome::Broken(error) => format!("{error:#}"),
            ConfigLoadOutcome::Absent => String::from("agent updates are not configured"),
            ConfigLoadOutcome::Loaded(_) if self.agent_info.is_none() => {
                String::from("the info of the installed agent is missing")
            }
            ConfigLoadOutcome::Loaded(_) => self.no_signature_keys_error(),
        }
    }

    fn no_signature_keys_error(&self) -> String {
        format!(
            "no signature_keys in {:?}, so no agent package can be verified. \
             Re-install the baked agent package.",
            self.config_path
        )
    }

    /// Ask the site behind `selected` which agent package it has for this host.
    ///
    /// The request carries the hash of the installed package and the error of
    /// the last update attempt: the site keeps no state about the host beyond
    /// what the host reports. It is authenticated by the client certificate of
    /// the connection alone - see [`super::connection`].
    ///
    /// # Returns
    ///
    /// [`UpdateAvailabilityStatus::Unavailable`] when the site states that it
    /// serves no agent updates.
    ///
    /// # Errors
    ///
    /// If nothing is known about the installed agent, if the site address
    /// cannot be assembled, or if the site does not answer with a status this
    /// controller can parse.
    pub fn request_update_status(
        &self,
        api: &impl agent_receiver_api::AgentUpdate,
        selected: &connection::UpdateConnection<'_>,
    ) -> AnyhowResult<UpdateAvailabilityStatus> {
        self.request_status(api, selected, None)
    }

    /// The site answers the status request only after it has authorized the
    /// UUID of `selected`.
    fn prove(
        &self,
        api: &impl agent_receiver_api::AgentUpdate,
        selected: &connection::UpdateConnection<'_>,
        registration: &LegacyRegistration,
    ) -> AnyhowResult<()> {
        let proof = registration.migration_proof(selected.site_id, &selected.connection.trust.uuid);
        let status = self.request_status(
            api,
            selected,
            Some(agent_receiver_api::LegacyRegistrationBody {
                host_name: &registration.host_name,
                proof: &proof,
            }),
        )?;
        if let UpdateAvailabilityStatus::Unavailable(_) = status {
            bail!("{} serves no agent updates", selected.site_id);
        }
        Ok(())
    }

    fn request_status(
        &self,
        api: &impl agent_receiver_api::AgentUpdate,
        selected: &connection::UpdateConnection<'_>,
        legacy_registration: Option<agent_receiver_api::LegacyRegistrationBody<'_>>,
    ) -> AnyhowResult<UpdateAvailabilityStatus> {
        let agent_info = self
            .agent_info
            .as_ref()
            .context("Cannot ask for an agent update without the info of the installed agent")?;
        let url = site_spec::make_site_url(selected.site_id, &selected.connection.receiver_port)?;
        match api.update_status(
            &url,
            &selected.connection.trust,
            &agent_receiver_api::UpdateStatusBody {
                platform: &agent_info.platform,
                installed_aghash: &agent_info.hash,
                last_error: self.reported_last_error(),
                legacy_registration,
            },
        ) {
            Ok(status) => Ok(UpdateAvailabilityStatus::Available(status)),
            Err(error) => match error.no_agent_updates() {
                Some(reason) => Ok(UpdateAvailabilityStatus::Unavailable(reason)),
                None => Err(Error::new(error).context(format!(
                    "Agent update status request to {} failed",
                    selected.site_id
                ))),
            },
        }
    }

    /// The package `status` offers, unless there is nothing to fetch.
    ///
    /// The one place that decides whether an update is due, so that the
    /// decision and the transfer cannot disagree about which package is meant.
    ///
    /// # Returns
    ///
    /// The package to fetch, or which of the two ways a fetch ends without one
    /// this is: the site offers no package, or offers the installed one. The
    /// reason is logged as well.
    ///
    /// # Errors
    ///
    /// If nothing is known about the installed agent.
    fn offered_update<'a>(
        &self,
        status: &'a agent_receiver_api::UpdateStatusResponse,
    ) -> AnyhowResult<OfferedUpdate<'a>> {
        let installed = &self
            .agent_info
            .as_ref()
            .context("Cannot decide on an agent update without the info of the installed agent")?
            .hash;
        let Some(offered) = status.target_agent.as_ref() else {
            log::info!("No agent package available for this host");
            return Ok(OfferedUpdate::NoPackage);
        };
        if offered.aghash == *installed {
            log::info!("The installed agent {installed} is the one the site offers");
            return Ok(OfferedUpdate::UpToDate(offered.aghash.clone()));
        }
        Ok(OfferedUpdate::Due(offered))
    }

    fn installed_agent(&self) -> AnyhowResult<&AgentInfo> {
        self.agent_info
            .as_ref()
            .context("Cannot download an agent update without the info of the installed agent")
    }

    /// Start the download of the package `offered`, which is not the
    /// installed one.
    ///
    /// # Returns
    ///
    /// [`PackageDownload::Unavailable`] when the site states that it serves no
    /// agent updates, and [`PackageDownload::Superseded`] when it answers 409.
    ///
    /// # Errors
    ///
    /// If nothing is known about the installed agent, if the site address
    /// cannot be assembled, or if the site does not deliver the package.
    fn start_download(
        &self,
        api: &impl agent_receiver_api::AgentUpdate,
        selected: &connection::UpdateConnection<'_>,
        offered: &agent_receiver_api::TargetAgent,
    ) -> AnyhowResult<PackageDownload> {
        let agent_info = self.installed_agent()?;
        let url = site_spec::make_site_url(selected.site_id, &selected.connection.receiver_port)?;
        match api.download_agent(
            &url,
            &selected.connection.trust,
            &agent_receiver_api::AgentDownloadBody {
                platform: &agent_info.platform,
                aghash: &offered.aghash,
            },
        ) {
            Ok(download) => Ok(PackageDownload::Started(download)),
            Err(ApiError::ResponseStatus {
                status: http::StatusCode::CONFLICT,
                ..
            }) => Ok(PackageDownload::Superseded),
            Err(error) => match error.no_agent_updates() {
                Some(reason) => Ok(PackageDownload::Unavailable(reason)),
                None => Err(Error::new(error).context(download_failed(&offered.aghash, selected))),
            },
        }
    }

    /// Read a started download into memory.
    ///
    /// The package is not verified here: it is held in memory until its
    /// signature has been checked, and only then written anywhere.
    ///
    /// # Errors
    ///
    /// If nothing is known about the installed agent, or if the download
    /// breaks off.
    fn read_package(
        &self,
        mut download: agent_receiver_api::AgentPackageStream,
        selected: &connection::UpdateConnection<'_>,
        offered: &agent_receiver_api::TargetAgent,
    ) -> AnyhowResult<UpdatePackage> {
        let agent_info = self.installed_agent()?;
        let mut bytes = Vec::new();
        io::Read::read_to_end(&mut download.body, &mut bytes)
            .with_context(|| download_failed(&offered.aghash, selected))?;
        log::info!(
            "Downloaded the agent package {} ({} bytes) from {}, installed is {}",
            offered.aghash,
            bytes.len(),
            selected.site_id,
            agent_info.hash
        );
        Ok(UpdatePackage {
            hash: offered.aghash.clone(),
            platform: agent_info.platform.clone(),
            bytes,
        })
    }

    /// The last error in the form the site gets it.
    fn reported_last_error(&self) -> Option<&str> {
        let error = self.state.last_error.as_deref()?;
        // By character, not by byte: slicing in the middle of a multi-byte
        // character would panic.
        let end = error
            .char_indices()
            .nth(LAST_ERROR_MAX_LEN)
            .map_or(error.len(), |(index, _)| index);
        Some(&error[..end])
    }

    pub fn signature_keys(&self) -> &[String] {
        self.loaded_config()
            .map_or(&[], |config| &config.signature_keys)
    }

    /// The configured signature keys as PEM blocks, which
    /// [`verification::certificates`] turns into certificates.
    fn signature_key_blocks(&self) -> Vec<x509_parser::pem::Pem> {
        verification::pem_blocks(self.signature_keys())
    }

    pub fn platform(&self) -> Option<&str> {
        self.agent_info.as_ref().map(|info| info.platform.as_str())
    }

    /// The error of the last update attempt, not the `load_error` of this run.
    pub fn last_error(&self) -> Option<&str> {
        self.state.last_error.as_deref()
    }

    /// The `agent_updates` entry of `cmk-agent-ctl status --json`.
    ///
    /// # Arguments
    ///
    /// * `registry` - resolves the UUID of the recorded update source to the
    ///   connection carrying it, which is where the receiver URL comes from
    ///
    /// # Returns
    ///
    /// `None` when no updater configuration is deployed
    ///
    /// A configuration that failed to load yields an entry carrying the load
    /// error. TD(4.6) carries the entry "whenever integrated updates are
    /// configured" and settles no case for one that does not load, so this is
    /// ours. It follows TD(4.9): a failure of the integrated updater has to
    /// stay visible. Omitting the entry would let the check report the Python
    /// updater as healthy while the integrated one is broken.
    ///
    /// A configuration that loaded without a signature key carries that as its
    /// error, for the same reason. `_check_cmk_agent_update_certificates` in
    /// `cmk/plugins/checkmk/agent_based/checkmk_agent.py` reports an empty key
    /// list as a notice and leaves the service OK, so without the error a host
    /// that can never update would look healthy on the site.
    ///
    /// A missing update source is an error for the same reason.
    ///
    /// The entry reports the failure, it does not raise it. `status` marks
    /// every problem it finds and exits 0, failing only when the report
    /// itself cannot be built; `update` is what exits 1 on a broken config.
    pub fn agent_updates(&self, registry: &Registry) -> Option<section::AgentUpdates> {
        let config_error = match &self.config {
            ConfigLoadOutcome::Absent => return None,
            ConfigLoadOutcome::Broken(error) => Some(format!("{error:#}")),
            ConfigLoadOutcome::Loaded(_) if self.signature_keys().is_empty() => {
                Some(self.no_signature_keys_error())
            }
            ConfigLoadOutcome::Loaded(_) => self.missing_source(registry),
        };
        Some(section::AgentUpdates::new(
            &self.state,
            self.agent_info.as_ref(),
            self.signature_keys(),
            self.update_url(registry),
            config_error.as_deref(),
        ))
    }

    /// Why a host configured for agent updates and registered with a site
    /// gets none: no update source is recorded.
    pub fn missing_source(&self, registry: &Registry) -> Option<String> {
        self.loaded_config()?;
        if self.state.source.is_some()
            || (registry.is_push_empty() && registry.is_standard_pull_empty())
        {
            return None;
        }
        Some(source::report_obstacle(&Obstacle::NoSource, registry))
    }

    /// The receiver URL of the recorded update source.
    ///
    /// # Returns
    ///
    /// `None` when no source is recorded yet, when the registry no longer
    /// holds its connection, or when the site address cannot be assembled.
    fn update_url(&self, registry: &Registry) -> Option<String> {
        let source = self.state.source.as_ref()?;
        let selected = connection::select(registry, source.uuid)?;
        site_spec::make_site_url(selected.site_id, &selected.connection.receiver_port)
            .ok()
            .map(String::from)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::test_helpers::TestRegistry;
    use crate::config::{ConnectionMode, TrustedConnection};
    use crate::environment::SetupMode;
    use base64::{engine::general_purpose::STANDARD as BASE64, Engine};
    use std::cell::RefCell;
    use std::fs::File;
    #[cfg(unix)]
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;
    use std::str::FromStr;
    use std::sync::LazyLock;

    use crate::agent_receiver_api::{TargetAgent, UpdateStatusResponse};

    const INSTALLED_HASH: &str = "0123456789abcdef";
    const TARGET_HASH: &str = "fedcba9876543210";
    const CONNECTION_UUID: &str = "2da62f8f-9e4a-4b1b-8b3a-1c1a0b0f1a01";
    const SOURCE_SITE: &str = "server/site";
    const OTHER_SITE: &str = "other-server/site";
    const CONFIG_FILE: &str = "cmk-agent-ctl-update.toml";
    const STATE_FILE: &str = "state.json";
    const PYTHON_UPDATER_STATE_FILE: &str = "cmk-update-agent.state";
    const PACKAGE_DIR: &str = "update";
    #[cfg(unix)]
    const INSTALL_RESULT_FILE: &str = "agent-install-result.json";
    const PACKAGE: &[u8] = b"an agent package";

    /// Length of a signature under the 2048 bit key of [`SITE_SIGNATURE`].
    /// A signature of any other length is rejected before it is verified.
    const RSA_SIGNATURE_LEN: usize = 256;

    const UPDATER_CONFIG_TOML: &str = "\
activated = false
interval = 60
signature_keys = [\"-----BEGIN CERTIFICATE-----\\nabc\\n-----END CERTIFICATE-----\\n\"]
";

    /// `checkmk.dat` as the bakery writes it: the agent file header, then the
    /// hash, with CRLF line endings throughout.
    #[cfg(windows)]
    const CHECKMK_DAT: &str = concat!(
        "# Created by Check_MK Agent Bakery.\r\n",
        "# This file is managed via WATO, do not edit manually or you\r\n",
        "# lose your changes next time when you update the agent.\r\n",
        "\r\n",
        "hash: 0123456789abcdef\r\n",
    );

    /// The agent info of the installed package, in the form the bakery writes it
    /// for the platform under test. Both carry the same hash.
    #[cfg(unix)]
    const AGENT_INFO: &str = r#"{"hash": "0123456789abcdef", "platform": "linux_deb"}"#;
    #[cfg(windows)]
    const AGENT_INFO: &str = CHECKMK_DAT;
    #[cfg(unix)]
    const SETUP_MODE: SetupMode = SetupMode::SingleDir;
    #[cfg(windows)]
    const SETUP_MODE: SetupMode = SetupMode::Classic;

    const SIGNATURE_KEY: &str = "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n";

    fn write(dir: &tempfile::TempDir, name: &str, content: &str) -> PathBuf {
        let path = dir.path().join(name);
        fs::write(&path, content).unwrap();
        path
    }

    #[test]
    fn test_load_config() {
        let dir = tempfile::TempDir::new().unwrap();
        assert_eq!(
            UpdaterConfig::load_if_configured(&write(&dir, "config.toml", UPDATER_CONFIG_TOML))
                .unwrap()
                .unwrap(),
            UpdaterConfig {
                activated: false,
                interval: 60,
                signature_keys: vec![String::from(
                    "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n"
                )],
                installer_socket: None,
            }
        );
    }

    #[test]
    fn test_load_config_missing_file_is_not_configured() {
        let dir = tempfile::TempDir::new().unwrap();
        assert!(
            UpdaterConfig::load_if_configured(&dir.path().join("config.toml"))
                .unwrap()
                .is_none()
        );
    }

    /// CMK-41889: Failure to read configuration metadata must not be
    /// interpreted as a missing configuration.
    ///
    /// In production, this may result from EACCES. The test uses a symlink
    /// loop to trigger ELOOP instead, making it independent of user permissions.
    #[cfg(unix)]
    #[test]
    fn test_load_config_unreachable_file_is_an_error() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("config.toml");
        std::os::unix::fs::symlink("config.toml", &path).unwrap();
        assert!(UpdaterConfig::load_if_configured(&path)
            .unwrap_err()
            .to_string()
            .contains("Failed to access the updater configuration"));
    }

    #[test]
    fn test_load_config_applies_defaults() {
        let dir = tempfile::TempDir::new().unwrap();
        assert_eq!(
            UpdaterConfig::load_if_configured(&write(&dir, "config.toml", ""))
                .unwrap()
                .unwrap(),
            UpdaterConfig {
                activated: true,
                interval: DEFAULT_INTERVAL,
                signature_keys: vec![],
                installer_socket: None,
            }
        );
    }

    #[test]
    fn test_load_config_ignores_unknown_keys() {
        let dir = tempfile::TempDir::new().unwrap();
        let config = UpdaterConfig::load_if_configured(&write(
            &dir,
            "config.toml",
            "interval = 60\nbaked_by_a_newer_site = \"whatever\"\n",
        ))
        .unwrap()
        .unwrap();
        assert_eq!(config.interval, 60);
    }

    #[test]
    fn test_load_config_malformed() {
        let dir = tempfile::TempDir::new().unwrap();
        assert!(
            UpdaterConfig::load_if_configured(&write(&dir, "config.toml", "interval = "))
                .unwrap_err()
                .to_string()
                .contains("Failed to load the updater configuration")
        );
    }

    #[test]
    fn test_load_state_missing_file_is_default() {
        let dir = tempfile::TempDir::new().unwrap();
        assert_eq!(
            UpdateState::load_missing_safe(&dir.path().join("state.json")).unwrap(),
            UpdateState::default()
        );
    }

    #[test]
    fn test_save_and_load_state() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");
        let state = UpdateState {
            source: Some(some_source()),
            last_check: Some(1759276800),
            last_update: Some(1759190400),
            next_check: Some(UNIX_EPOCH + Duration::from_secs(1759280400)),
            pending_hash: Some(String::from("0123456789abcdef")),
            last_error: Some(String::from("boom")),
        };

        state.save(&path).unwrap();

        assert_eq!(UpdateState::load(&path).unwrap(), state);
    }

    /// The source of the one connection the test registry carries.
    fn some_source() -> UpdateSource {
        UpdateSource {
            uuid: uuid::Uuid::from_str(CONNECTION_UUID).unwrap(),
            no_agent_updates: None,
        }
    }

    /// The source of a second registration at another site, to tell a kept
    /// source from a replaced one.
    fn other_source() -> UpdateSource {
        UpdateSource {
            uuid: uuid::Uuid::from_str("8f0e3a1c-5b2d-4e6f-9a7b-0c1d2e3f4a5b").unwrap(),
            no_agent_updates: None,
        }
    }

    /// The source the updater saved to its state file.
    fn saved_source(updater: &Updater) -> Option<UpdateSource> {
        UpdateState::load(&updater.state_path).unwrap().source
    }

    /// A registry holding the connection of every `(site, source)` pair.
    fn registry_with_the_connections_of(sources: &[(&str, &UpdateSource)]) -> TestRegistry {
        sources
            .iter()
            .fold(TestRegistry::new(), |registry, (site, source)| {
                registry.add_connection(&ConnectionMode::Pull, site, source.uuid)
            })
    }

    fn authorized_connection_of(source: &UpdateSource) -> AddedConnection {
        AddedConnection::new(
            source.uuid,
            agent_receiver_api::AgentUpdateAuthorization::Authorized,
        )
    }

    /// CMK-39588 AC4: written without an update configuration, and without a site.
    #[test]
    fn test_reconcile_source_writes_the_uuid() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);

        Updater::determine_source(
            &paths,
            &[authorized_connection_of(&some_source())],
            &UpdaterRegistration::Overwrite,
            &registry_with_the_connections_of(&[(SOURCE_SITE, &some_source())]).registry,
        )
        .unwrap();

        let state: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&paths.updater_state_path).unwrap()).unwrap();
        assert_eq!(
            state["source"],
            serde_json::json!({"uuid": CONNECTION_UUID})
        );
    }

    #[test]
    fn test_reconcile_source_without_a_change_takes_no_lock() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);

        Updater::determine_source(
            &paths,
            &[authorized_connection_of(&some_source())],
            &UpdaterRegistration::Manual,
            &registry_with_the_connections_of(&[(SOURCE_SITE, &some_source())]).registry,
        )
        .unwrap();

        assert!(!paths.updater_package_dir.exists());
    }

    #[test]
    fn test_reconcile_source_drops_a_source_whose_connection_is_gone() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        UpdateState {
            source: Some(some_source()),
            ..Default::default()
        }
        .save(&paths.updater_state_path)
        .unwrap();

        Updater::determine_source(
            &paths,
            &[],
            &UpdaterRegistration::Manual,
            &TestRegistry::new().registry,
        )
        .unwrap();

        assert_eq!(
            UpdateState::load(&paths.updater_state_path).unwrap().source,
            None
        );
    }

    #[test]
    fn test_settle_pending_install_without_a_pending_package_changes_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let state = UpdateState {
            last_error: Some(String::from("boom")),
            ..Default::default()
        };
        let mut updater = writable_in(&dir, state.clone());

        updater.settle_pending_install().unwrap();

        assert_eq!(updater.state, state);
    }

    #[test]
    fn test_settle_pending_install_records_the_applied_update() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                pending_hash: Some(String::from(INSTALLED_HASH)),
                last_error: Some(String::from("boom")),
                ..Default::default()
            },
        );

        updater.settle_pending_install().unwrap();

        let saved = UpdateState::load(&updater.state_path).unwrap();
        assert!(saved.last_update.is_some());
        assert_eq!(saved.pending_hash, None);
        assert_eq!(saved.last_error, None);
    }

    /// CMK-40789, TC-AU-044: on Windows the controller learns the outcome of a
    /// hand-off only from the installed hash on a later cycle. A hash that still
    /// differs from `pending_hash` is a failed installation.
    #[test]
    fn test_settle_pending_install_records_the_failed_install() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                pending_hash: Some(String::from(TARGET_HASH)),
                ..Default::default()
            },
        );

        updater.settle_pending_install().unwrap();

        let saved = UpdateState::load(&updater.state_path).unwrap();
        assert_eq!(saved.pending_hash, None);
        assert_eq!(saved.last_update, None);
        assert_eq!(
            saved.last_error.unwrap(),
            "The installation of agent package fedcba9876543210 did not take effect, \
             the installed agent is 0123456789abcdef"
        );
    }

    /// The package manager's own error explains a failure better than the
    /// hashes do.
    #[cfg(unix)]
    #[test]
    fn test_settle_pending_install_reports_the_install_steps_error() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                pending_hash: Some(String::from(TARGET_HASH)),
                ..Default::default()
            },
        );
        fs::write(
            &updater.install_result_path,
            r#"{"aghash": "fedcba9876543210", "success": false, "error": "dpkg failed", "finished": 1759276800}"#,
        )
        .unwrap();

        updater.settle_pending_install().unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path)
                .unwrap()
                .last_error
                .unwrap(),
            "The installation of agent package fedcba9876543210 failed: dpkg failed"
        );
    }

    /// A report about another package says nothing about the pending one.
    #[cfg(unix)]
    #[test]
    fn test_settle_pending_install_ignores_the_result_of_another_package() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                pending_hash: Some(String::from(TARGET_HASH)),
                ..Default::default()
            },
        );
        fs::write(
            &updater.install_result_path,
            r#"{"aghash": "1111111111111111", "success": false, "error": "dpkg failed", "finished": 1759276800}"#,
        )
        .unwrap();

        updater.settle_pending_install().unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path)
                .unwrap()
                .last_error
                .unwrap(),
            "The installation of agent package fedcba9876543210 did not take effect, \
             the installed agent is 0123456789abcdef"
        );
    }

    /// Without the info of the installed agent there is nothing to compare
    /// with, so the note stays for a later run.
    #[test]
    fn test_settle_pending_install_without_agent_info_keeps_the_note() {
        let dir = tempfile::TempDir::new().unwrap();
        let state = UpdateState {
            pending_hash: Some(String::from(TARGET_HASH)),
            ..Default::default()
        };
        let mut updater = writable_in(&dir, state.clone());
        updater.updater.agent_info = None;

        updater.settle_pending_install().unwrap();

        assert_eq!(updater.state, state);
    }

    /// The site quotes the error back to the administrator, so the cause must
    /// survive the context the cycle wraps it in.
    #[test]
    fn test_record_error_keeps_the_cause() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(&dir, UpdateState::default());
        let error = Error::msg("connection refused").context("Agent update status request failed");

        updater.record_error(&error).unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path)
                .unwrap()
                .last_error
                .unwrap(),
            "Agent update status request failed: connection refused"
        );
    }

    #[test]
    fn test_clear_last_error_removes_the_recorded_error() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                last_error: Some(String::from("boom")),
                ..Default::default()
            },
        );

        updater.clear_last_error().unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path).unwrap().last_error,
            None
        );
    }

    #[test]
    fn test_record_source_unavailable_marks_the_saved_source() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                source: Some(some_source()),
                ..Default::default()
            },
        );

        updater
            .record_source_unavailable(NoAgentUpdates::CommunityEdition)
            .unwrap();

        assert_eq!(
            saved_source(&updater).unwrap().no_agent_updates,
            Some(NoAgentUpdates::CommunityEdition)
        );
    }

    /// CMK-39594 AC8: an answer of the site is recorded as the last check.
    #[test]
    fn test_an_answered_status_request_records_the_last_check() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                source: Some(some_source()),
                ..Default::default()
            },
        );
        let before = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs();

        let answer = updater
            .ask_update_source(
                &registry.registry,
                &TestApi::new(Some(TARGET_HASH)),
                SignatureCheck::Required,
            )
            .unwrap();
        updater.record_answer(&answer).unwrap();

        assert!(UpdateState::load(&updater.state_path).unwrap().last_check >= Some(before));
    }

    /// CMK-39594 AC8: a 501 is no answer, so the last check stays.
    #[test]
    fn test_a_site_without_agent_updates_is_no_answer() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let mut updater = writable_in(
            &dir,
            UpdateState {
                source: Some(some_source()),
                last_check: Some(1_759_276_800),
                ..Default::default()
            },
        );

        let answer = updater
            .ask_update_source(
                &registry.registry,
                &RefusingApi::status_without_agent_updates(),
                SignatureCheck::Required,
            )
            .unwrap();
        updater.record_answer(&answer).unwrap();

        assert_eq!(updater.state.last_check, Some(1_759_276_800));
    }

    #[test]
    fn test_record_next_check_saves_it() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(&dir, UpdateState::default());

        let due = UNIX_EPOCH + Duration::from_secs(1_759_276_800);

        updater.record_next_check(due).unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path).unwrap().next_check,
            Some(due)
        );
    }

    /// The note is written before the hand-over, which may not return.
    #[test]
    fn test_store_pending_hash_saves_the_note() {
        let dir = tempfile::TempDir::new().unwrap();
        let mut updater = writable_in(&dir, UpdateState::default());

        updater
            .store_pending_hash(&TARGET_HASH.parse().unwrap())
            .unwrap();

        assert_eq!(
            UpdateState::load(&updater.state_path)
                .unwrap()
                .pending_hash
                .unwrap(),
            TARGET_HASH
        );
    }

    /// A 3.0 daily from before the reason was recorded marked the source with
    /// `available`.
    #[test]
    fn test_state_file_with_the_former_mark_of_the_source_loads() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");
        fs::write(
            &path,
            format!(
                r#"{{"source": {{"uuid": "{CONNECTION_UUID}", "available": false}},
                    "last_check": null, "last_update": null, "next_check": null,
                    "pending_hash": null, "last_error": null}}"#
            ),
        )
        .unwrap();

        let state = UpdateState::load(&path).unwrap();

        assert_eq!(state.source, Some(some_source()));
    }

    #[test]
    fn test_state_file_keys_the_source_by_uuid() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");

        UpdateState {
            source: Some(some_source()),
            ..Default::default()
        }
        .save(&path)
        .unwrap();

        let written = fs::read_to_string(&path).unwrap();
        assert!(written.contains(&format!(r#""uuid": "{CONNECTION_UUID}""#)));
    }

    #[test]
    fn test_save_state_overwrites_previous_state() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");
        UpdateState {
            last_check: Some(1759276800),
            ..Default::default()
        }
        .save(&path)
        .unwrap();

        UpdateState::default().save(&path).unwrap();

        assert_eq!(UpdateState::load(&path).unwrap(), UpdateState::default());
    }

    #[test]
    fn test_save_state_leaves_no_temporary_file_behind() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");

        UpdateState::default().save(&path).unwrap();

        assert!(!tmp_path_for_atomical_save(&path).exists());
    }

    #[test]
    fn test_save_state_to_missing_directory() {
        let dir = tempfile::TempDir::new().unwrap();

        assert!(UpdateState::default()
            .save(&dir.path().join("nowhere").join("state.json"))
            .is_err());
    }

    #[cfg(unix)]
    #[test]
    fn test_load_agent_info() {
        let dir = tempfile::TempDir::new().unwrap();
        assert_eq!(
            AgentInfo::load(&write(
                &dir,
                "agent_info.json",
                // agent_controller_user is written by the bakery, but of no
                // interest to the controller - it runs as that user.
                r#"{"hash": "0123456789abcdef", "platform": "linux_deb", "agent_controller_user": "cmk-agent"}"#,
            ))
            .unwrap(),
            AgentInfo {
                hash: INSTALLED_HASH.parse().unwrap(),
                platform: String::from("linux_deb"),
            }
        );
    }

    #[test]
    fn test_load_agent_info_missing_file() {
        let dir = tempfile::TempDir::new().unwrap();
        assert!(AgentInfo::load(&dir.path().join("missing")).is_err());
    }

    /// CMK-40789, TC-AU-048: `checkmk.dat` carries the installed hash on Windows.
    #[cfg(windows)]
    #[test]
    fn test_load_agent_info_from_dat() {
        let dir = tempfile::TempDir::new().unwrap();
        assert_eq!(
            AgentInfo::load(&write(&dir, "checkmk.dat", CHECKMK_DAT)).unwrap(),
            AgentInfo {
                hash: INSTALLED_HASH.parse().unwrap(),
                platform: String::from("windows_msi"),
            }
        );
    }

    #[cfg(windows)]
    #[test]
    fn test_load_agent_info_without_hash() {
        let dir = tempfile::TempDir::new().unwrap();
        assert!(
            AgentInfo::load(&write(&dir, "checkmk.dat", "# just a comment\r\n"))
                .unwrap_err()
                .to_string()
                .contains("No \"hash\"")
        );
    }

    #[cfg(windows)]
    #[test]
    fn test_load_agent_info_with_an_empty_hash() {
        let dir = tempfile::TempDir::new().unwrap();
        assert!(AgentInfo::load(&write(&dir, "checkmk.dat", "hash:\r\n")).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn test_save_state_is_readable_by_the_owner_only() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");

        UpdateState::default().save(&path).unwrap();

        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            STATE_FILE_MODE
        );
    }

    /// A temporary file left behind by an interrupted save is reused, and
    /// `mode` has no effect on an existing file - so the save has to narrow it.
    #[cfg(unix)]
    #[test]
    fn test_save_state_narrows_a_leftover_temporary_file() {
        let dir = tempfile::TempDir::new().unwrap();
        let path = dir.path().join("state.json");
        let tmp_path = write(&dir, "state.json.tmp", "leftover");
        fs::set_permissions(&tmp_path, fs::Permissions::from_mode(0o644)).unwrap();

        UpdateState::default().save(&path).unwrap();

        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            STATE_FILE_MODE
        );
    }

    /// The layout that keeps all three artifacts below one directory, so that it
    /// can be set up in a temporary one: the single-directory layout on Unix, the
    /// classic layout on Windows, where the agent info sits in `install` below
    /// the controller's home.
    fn artifact_paths(dir: &tempfile::TempDir) -> PathResolver {
        let paths = PathResolver::new(SETUP_MODE, dir.path());
        for path in [
            &paths.updater_config_path,
            &paths.updater_state_path,
            &paths.agent_info_path,
        ] {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
        }
        paths
    }

    #[test]
    fn test_updater_new_loads_the_three_artifacts() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        fs::write(&paths.updater_config_path, UPDATER_CONFIG_TOML).unwrap();
        UpdateState {
            last_check: Some(1759276800),
            ..Default::default()
        }
        .save(&paths.updater_state_path)
        .unwrap();
        fs::write(&paths.agent_info_path, AGENT_INFO).unwrap();

        let updater = Updater::new(&paths);

        assert!(updater.load_error.is_none());
        assert_eq!(updater.loaded_config().unwrap().interval, 60);
        assert_eq!(updater.state.last_check, Some(1759276800));
        assert_eq!(updater.agent_info.unwrap().hash.as_str(), INSTALLED_HASH);
    }

    #[test]
    fn test_updater_new_tolerates_missing_artifacts() {
        let dir = tempfile::TempDir::new().unwrap();

        let updater = Updater::new(&artifact_paths(&dir));

        assert!(!updater.is_configured().unwrap());
        assert_eq!(updater.state, UpdateState::default());
        assert!(updater.agent_info.is_none());
    }

    /// A missing agent info is the only load failure on a host without any
    /// updater artifacts: config and state have a defined absent state.
    #[test]
    fn test_updater_new_without_artifacts_is_not_operational() {
        let dir = tempfile::TempDir::new().unwrap();

        let updater = Updater::new(&artifact_paths(&dir));

        assert!(updater.load_error.is_some());
        assert!(!updater.is_operational());
    }

    /// A broken configuration must not read as "not configured": the operator
    /// has to learn that it is broken, and which file.
    #[test]
    fn test_updater_new_survives_a_malformed_config() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        fs::write(&paths.updater_config_path, "interval = ").unwrap();

        let updater = Updater::new(&paths);

        assert!(!updater.is_operational());
        // The context quotes the path with `{:?}`, which escapes the separators
        // of a Windows path, so the expectation has to be built the same way.
        assert!(updater
            .is_configured()
            .unwrap_err()
            .to_string()
            .contains(&format!("{:?}", paths.updater_config_path)));
    }

    /// CMK-40789, TC-AU-048: on Windows the reported installed hash comes from
    /// `install\checkmk.dat`, because there is no `agent_info.json`.
    #[cfg(windows)]
    #[test]
    fn test_agent_updates_report_the_installed_hash_from_checkmk_dat() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        fs::write(&paths.updater_config_path, UPDATER_CONFIG_TOML).unwrap();
        fs::write(dir.path().join("install").join("checkmk.dat"), CHECKMK_DAT).unwrap();

        let entry = entry_of(Updater::new(&paths), &registry_with_one_connection());

        assert_eq!(entry["aghash"], INSTALLED_HASH);
    }

    /// CMK-40789, TC-AU-045: `InstallCapFile` unpacks the file into the home
    /// directory, and the controller has to read it from there. The content is
    /// what the bakery writes for Windows.
    #[cfg(windows)]
    #[test]
    fn test_updater_reads_the_update_config_from_the_home_dir() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        fs::write(
            dir.path().join("cmk-agent-ctl-update.toml"),
            concat!(
                "# Created by Check_MK Agent Bakery.\r\n",
                "# This file is managed via WATO, do not edit manually or you\r\n",
                "# lose your changes next time when you update the agent.\r\n",
                "\r\n",
                "activated = true\r\n",
                "interval = 3600\r\n",
                "signature_keys = [\r\n",
                "    \"-----BEGIN CERTIFICATE-----\\nabc\\n-----END CERTIFICATE-----\\n\",\r\n",
                "]\r\n",
            ),
        )
        .unwrap();

        let updater = Updater::new(&paths);

        assert_eq!(
            updater.loaded_config().unwrap(),
            &UpdaterConfig {
                activated: true,
                interval: 3600,
                signature_keys: vec![String::from(SIGNATURE_KEY)],
                installer_socket: None,
            }
        );
    }

    /// The lock is real: no other handle can take it while the writable
    /// updater lives, and one can once it is dropped. `artifact_paths` leaves
    /// the download directory missing, so taking the lock has to create it.
    #[test]
    fn test_writable_holds_the_update_lock_until_dropped() {
        let dir = tempfile::TempDir::new().unwrap();
        let paths = artifact_paths(&dir);
        let lock_path = paths.updater_package_dir.join("update.lock");

        let updater = Updater::writable(&paths).unwrap();

        assert!(File::open(&lock_path).unwrap().try_lock().is_err());

        drop(updater);

        assert!(File::open(&lock_path).unwrap().try_lock().is_ok());
    }

    /// The contract with `CheckForUpdateFile` in `agents/wnx`: the agent service
    /// installs whatever `check_mk_agent.msi` it finds in the update directory.
    #[cfg(windows)]
    #[test]
    fn test_hand_over_msi_leaves_the_package_as_check_mk_agent_msi() {
        let dir = tempfile::TempDir::new().unwrap();
        let updater = updater_spooling_into(&dir);
        fs::create_dir_all(&updater.package_dir).unwrap();
        let package = updater.package_dir.join("fedcba9876543210.msi");
        fs::write(&package, PACKAGE).unwrap();
        fs::write(
            updater.package_dir.join("check_mk_agent.msi"),
            b"an older one",
        )
        .unwrap();

        let handed_over = updater.hand_over_msi(&package).unwrap();

        assert_eq!(handed_over, updater.package_dir.join("check_mk_agent.msi"));
        assert_eq!(fs::read(&handed_over).unwrap(), PACKAGE);
        assert!(!package.exists());
    }

    #[test]
    fn test_interval_of_the_loaded_configuration() {
        let config = UpdaterConfig {
            interval: 900,
            ..some_config().unwrap()
        };

        assert_eq!(
            updater(Some(config), some_agent_info()).interval(),
            Duration::from_secs(900)
        );
    }

    #[test]
    fn test_interval_without_a_configuration_falls_back_to_the_default() {
        assert_eq!(
            updater(None, some_agent_info()).interval(),
            Duration::from_secs(DEFAULT_INTERVAL)
        );
    }

    /// An interval of 0 would make the daemon ask the site in a tight loop.
    #[test]
    fn test_interval_never_drops_below_the_minimum() {
        let config = UpdaterConfig {
            interval: 0,
            ..some_config().unwrap()
        };

        assert_eq!(
            updater(Some(config), some_agent_info()).interval(),
            MIN_INTERVAL
        );
    }

    #[test]
    fn test_summary_without_config_and_agent_info() {
        let summary = updater(None, None).summary();

        assert!(summary.starts_with("operational: false, config 'not configured'"));
        assert!(summary.contains("agent hash 'unknown'"));
    }

    #[test]
    fn test_summary_reports_the_state() {
        let summary = Updater {
            state: UpdateState {
                last_check: Some(1759276800),
                last_error: Some(String::from("https://site.example/check_mk is unreachable")),
                ..Default::default()
            },
            ..updater(some_config(), some_agent_info())
        }
        .summary();

        assert!(summary.contains("last_check: Some(1759276800)"));
        assert!(summary.contains("site.example"));
    }

    #[test]
    fn test_summary_reports_the_load_error() {
        let summary = Updater {
            load_error: Some(Error::msg("broken artifact")),
            ..updater(some_config(), some_agent_info())
        }
        .summary();

        assert!(summary.starts_with("operational: false, error 'broken artifact', config '"));
    }

    #[test]
    fn test_summary_reports_config_and_hash_but_no_signature_keys() {
        let updater = Updater {
            config: ConfigLoadOutcome::Loaded(UpdaterConfig {
                signature_keys: vec![String::from(SIGNATURE_KEY)],
                ..some_config().unwrap()
            }),
            ..updater(some_config(), some_agent_info())
        };

        let summary = updater.summary();

        assert!(summary.starts_with("operational: true, config '"));
        assert!(summary.contains("activated: true, interval 60"));
        assert!(summary.contains("0123456789abcdef"));
        // Carried by the updater, deliberately kept out of the log line.
        assert_eq!(updater.signature_keys(), [String::from(SIGNATURE_KEY)]);
        assert!(!summary.contains("BEGIN CERTIFICATE"));
    }

    /// CMK-43247: the -v line says how many trust anchors the configuration
    /// carries, so a configuration that verifies nothing shows in the log.
    #[test]
    fn test_summary_reports_the_number_of_signature_keys() {
        assert!(updater(some_config(), some_agent_info())
            .summary()
            .contains("signature keys: 1"));
    }

    #[test]
    fn test_summary_reports_a_configuration_without_signature_keys() {
        assert!(updater(config_without_signature_keys(), some_agent_info())
            .summary()
            .contains("signature keys: 0"));
    }

    /// CMK-43247: the reason names the file and the setting, so that nobody
    /// looks for the cause in the agent updater rule of the site.
    #[test]
    fn test_the_reason_without_signature_keys_names_file_and_setting() {
        let updater = Updater {
            config_path: PathBuf::from(
                "/opt/checkmk/agent/default/package/config/cmk-agent-ctl-update.toml",
            ),
            ..updater(config_without_signature_keys(), some_agent_info())
        };

        assert_eq!(
            updater.not_operational_reason(),
            "no signature_keys in \"/opt/checkmk/agent/default/package/config/\
             cmk-agent-ctl-update.toml\", so no agent package can be verified. \
             Re-install the baked agent package."
        );
    }

    #[test]
    fn test_the_reason_names_the_missing_agent_info_before_the_missing_key() {
        let updater = updater(config_without_signature_keys(), None);

        assert_eq!(
            updater.not_operational_reason(),
            "the info of the installed agent is missing"
        );
    }

    #[test]
    fn test_is_not_operational_without_a_signature_key() {
        assert!(!updater(config_without_signature_keys(), some_agent_info()).is_operational());
    }

    #[test]
    fn test_signature_keys_without_a_config() {
        assert!(updater(None, some_agent_info()).signature_keys().is_empty());
    }

    #[test]
    fn test_platform_of_the_installed_package() {
        assert_eq!(
            updater(some_config(), some_agent_info()).platform(),
            Some("linux_deb")
        );
        assert_eq!(updater(some_config(), None).platform(), None);
    }

    #[test]
    fn test_last_error_of_the_state() {
        let updater = Updater {
            state: UpdateState {
                last_error: Some(String::from("https://site.example/check_mk is unreachable")),
                ..Default::default()
            },
            ..updater(some_config(), some_agent_info())
        };

        assert_eq!(
            updater.last_error(),
            Some("https://site.example/check_mk is unreachable")
        );
    }

    #[test]
    fn test_last_error_of_a_state_without_one() {
        assert_eq!(updater(some_config(), some_agent_info()).last_error(), None);
    }

    /// No configuration means the check keeps reading
    /// `cmk_update_agent_status`, so the entry has to be absent rather than
    /// empty.
    #[test]
    fn test_agent_updates_are_absent_without_a_configuration() {
        let registry = registry_with_one_connection();

        assert!(updater(None, some_agent_info())
            .agent_updates(&registry.registry)
            .is_none());
    }

    #[test]
    fn test_agent_updates_of_a_configured_host() {
        let registry = registry_with_one_connection();

        let entry = entry_of(
            updater_with_source(some_config(), some_agent_info()),
            &registry,
        );

        assert_eq!(entry["aghash"], INSTALLED_HASH);
        assert_eq!(entry["update_url"], "https://server:8000/site");
        assert_eq!(entry["error"], serde_json::Value::Null);
    }

    #[test]
    fn test_agent_updates_of_a_broken_configuration_carry_the_load_error() {
        let registry = registry_with_one_connection();
        let updater = Updater {
            config: ConfigLoadOutcome::Broken(Error::msg("no valid TOML")),
            ..updater_with_source(None, some_agent_info())
        };

        let entry = entry_of(updater, &registry);

        assert_eq!(entry["error"], "no valid TOML");
        assert_eq!(entry["aghash"], INSTALLED_HASH);
    }

    #[test]
    fn test_agent_updates_report_the_configuration_error_before_the_cycle_error() {
        let registry = registry_with_one_connection();
        let updater = Updater {
            config: ConfigLoadOutcome::Broken(Error::msg("no valid TOML")),
            state: UpdateState {
                last_error: Some(String::from("receiver unreachable")),
                ..UpdateState::default()
            },
            ..updater(None, some_agent_info())
        };

        assert_eq!(
            entry_of(updater, &registry)["error"],
            "no valid TOML\nreceiver unreachable"
        );
    }

    /// CMK-43247: the site's check leaves a service OK when the key list is
    /// merely empty, so the entry has to carry the defect as an error.
    #[test]
    fn test_agent_updates_reports_a_configuration_without_signature_keys() {
        let registry = registry_with_one_connection();
        let updater = updater(config_without_signature_keys(), some_agent_info());

        assert_eq!(
            entry_of(updater, &registry)["error"],
            "no signature_keys in \"cmk-agent-ctl-update.toml\", so no agent package \
             can be verified. Re-install the baked agent package."
        );
    }

    #[test]
    fn test_agent_updates_of_a_healthy_configuration_reports_no_error() {
        let registry = registry_with_one_connection();
        let updater = updater_with_source(some_config(), some_agent_info());

        assert_eq!(
            entry_of(updater, &registry)["error"],
            serde_json::Value::Null
        );
    }

    /// CMK-43254: the site's check leaves a service OK without an update
    /// source, so the entry has to carry it as an error, naming the refusal.
    #[test]
    fn test_agent_updates_without_an_update_source_name_the_refusal() {
        let registry = TestRegistry::new().add_connection(
            &ConnectionMode::Pull,
            "server/site",
            crate::config::TrustedConnectionWithRemote {
                agent_update_authorization:
                    agent_receiver_api::AgentUpdateAuthorization::NotPermitted,
                ..crate::config::TrustedConnectionWithRemote::from(uuid::Uuid::new_v4())
            },
        );
        let updater = updater(some_config(), some_agent_info());

        assert_eq!(
            entry_of(updater, &registry)["error"],
            format!(
                "No agent update is possible for this host: no update source is recorded.\n{}",
                source::not_permitted_message(&"server/site".parse().unwrap())
            )
        );
    }

    /// A host that is registered with no site has nothing to register again.
    #[test]
    fn test_agent_updates_of_an_unregistered_host_report_no_missing_source() {
        let registry = TestRegistry::new();
        let updater = updater(some_config(), some_agent_info());

        assert_eq!(
            entry_of(updater, &registry)["error"],
            serde_json::Value::Null
        );
    }

    /// A registration prints no missing source on a host whose package ships
    /// no update configuration.
    #[test]
    fn test_no_missing_source_without_a_configuration() {
        let registry = registry_with_one_connection();

        assert_eq!(
            updater(None, some_agent_info()).missing_source(&registry.registry),
            None
        );
    }

    /// The source is resolved through the registry on every call, so a
    /// connection that was deleted leaves no URL behind.
    #[test]
    fn test_agent_updates_without_the_connection_of_the_source() {
        let registry = TestRegistry::new();

        let entry = entry_of(
            updater_with_source(some_config(), some_agent_info()),
            &registry,
        );

        assert_eq!(entry["update_url"], serde_json::Value::Null);
    }

    fn entry_of(updater: Updater, registry: &TestRegistry) -> serde_json::Value {
        serde_json::to_value(updater.agent_updates(&registry.registry).unwrap()).unwrap()
    }

    fn some_config() -> Option<UpdaterConfig> {
        Some(UpdaterConfig {
            activated: true,
            interval: 60,
            signature_keys: vec![String::from(SIGNATURE_KEY)],
            installer_socket: None,
        })
    }

    /// A configuration the bakery would not write: no signature key, so the
    /// host can verify no agent package (CMK-43247).
    fn config_without_signature_keys() -> Option<UpdaterConfig> {
        Some(UpdaterConfig {
            signature_keys: vec![],
            ..some_config().unwrap()
        })
    }

    /// A configuration that accepts what the site signed in [`SITE_SIGNATURE`].
    fn config_trusting_the_signer() -> Option<UpdaterConfig> {
        Some(UpdaterConfig {
            signature_keys: vec![SITE_SIGNATURE.certificate.clone()],
            ..some_config().unwrap()
        })
    }

    /// A configuration whose one signature key signed nothing, to tell "no key
    /// configured" apart from "the key is not the one the site signed with".
    ///
    /// The certificate is for an elliptic curve key - fast
    fn config_trusting_a_stranger() -> Option<UpdaterConfig> {
        let key_pair = rcgen::KeyPair::generate_for(&rcgen::PKCS_ECDSA_P256_SHA256).unwrap();
        let certificate = rcgen::CertificateParams::default()
            .self_signed(&key_pair)
            .unwrap();
        Some(UpdaterConfig {
            signature_keys: vec![pem_rfc7468::encode_string(
                "CERTIFICATE",
                pem_rfc7468::LineEnding::LF,
                certificate.der(),
            )
            .unwrap()],
            ..some_config().unwrap()
        })
    }

    fn some_agent_info() -> Option<AgentInfo> {
        Some(AgentInfo {
            hash: INSTALLED_HASH.parse().unwrap(),
            platform: String::from("linux_deb"),
        })
    }

    /// The state plays no role for [`Updater::is_operational`].
    fn updater(config: Option<UpdaterConfig>, agent_info: Option<AgentInfo>) -> Updater {
        Updater {
            config: config.map_or(ConfigLoadOutcome::Absent, ConfigLoadOutcome::Loaded),
            state: UpdateState::default(),
            agent_info,
            load_error: None,
            config_path: PathBuf::from(CONFIG_FILE),
            state_path: PathBuf::from(STATE_FILE),
            package_dir: PathBuf::from(PACKAGE_DIR),
            #[cfg(unix)]
            install_result_path: PathBuf::from(INSTALL_RESULT_FILE),
            python_updater_state_path: PathBuf::from(PYTHON_UPDATER_STATE_FILE),
        }
    }

    /// An updater whose registration recorded the connection of
    /// [`registry_with_one_connection`] as its update source.
    fn updater_with_source(
        config: Option<UpdaterConfig>,
        agent_info: Option<AgentInfo>,
    ) -> Updater {
        Updater {
            state: UpdateState {
                source: Some(some_source()),
                ..Default::default()
            },
            ..updater(config, agent_info)
        }
    }

    /// An updater that writes its state into `dir`, and finds the state of the
    /// Python updater there.
    fn updater_in(dir: &tempfile::TempDir, state: UpdateState) -> Updater {
        Updater {
            state,
            state_path: dir.path().join(STATE_FILE),
            #[cfg(unix)]
            install_result_path: dir.path().join(INSTALL_RESULT_FILE),
            python_updater_state_path: dir.path().join(PYTHON_UPDATER_STATE_FILE),
            ..updater(some_config(), some_agent_info())
        }
    }

    /// [`updater_in`], allowed to write its state.
    fn writable_in(dir: &tempfile::TempDir, state: UpdateState) -> WritableUpdater {
        WritableUpdater {
            updater: updater_in(dir, state),
            _serialisation_lock: WriteLock::acquire(
                &dir.path().join("update.lock"),
                NonZeroU32::MIN,
                Duration::ZERO,
            )
            .unwrap(),
        }
    }

    /// An updater that spools the package it fetches into `dir`, and trusts
    /// the certificate the test site signs with.
    fn updater_spooling_into(dir: &tempfile::TempDir) -> Updater {
        Updater {
            package_dir: dir.path().join(PACKAGE_DIR),
            ..updater_with_source(config_trusting_the_signer(), some_agent_info())
        }
    }

    #[test]
    fn test_is_operational_with_config_and_agent_info() {
        assert!(updater(some_config(), some_agent_info()).is_operational());
    }

    #[test]
    fn test_is_not_operational_without_config_or_agent_info() {
        assert!(!updater(some_config(), None).is_operational());
        assert!(!updater(None, some_agent_info()).is_operational());
        assert!(!updater(None, None).is_operational());
    }

    #[test]
    fn test_is_not_operational_after_a_load_error() {
        let updater = Updater {
            load_error: Some(Error::msg("broken artifact")),
            ..updater(some_config(), some_agent_info())
        };

        assert!(!updater.is_operational());
    }

    #[test]
    fn test_is_operational_when_not_activated() {
        let config = UpdaterConfig {
            activated: false,
            ..some_config().unwrap()
        };

        assert!(updater(Some(config), some_agent_info()).is_operational());
    }

    #[test]
    fn test_is_activated() {
        assert!(updater(some_config(), some_agent_info()).is_activated());
    }

    #[test]
    fn test_is_not_activated_without_config() {
        assert!(!updater(None, some_agent_info()).is_activated());
    }

    /// A registry holding the one connection that could serve agent updates.
    fn registry_with_one_connection() -> TestRegistry {
        registry_with_the_connections_of(&[(SOURCE_SITE, &some_source())])
    }

    #[test]
    fn test_maybe_update_agent_selects_a_connection() {
        let registry = registry_with_one_connection();

        assert!(updater_with_source(some_config(), some_agent_info())
            .handle_update_cycle(&registry.registry));
    }

    #[test]
    fn test_maybe_update_agent_without_a_reachable_site() {
        let registry = TestRegistry::new();

        assert!(!updater_with_source(some_config(), some_agent_info())
            .handle_update_cycle(&registry.registry));
    }

    #[test]
    fn test_maybe_update_agent_when_not_operational() {
        let registry = registry_with_one_connection();

        assert!(!updater(some_config(), None).handle_update_cycle(&registry.registry));
    }

    /// TC-AU-076: a deactivated updater skips the cycle instead of asking the site.
    #[test]
    fn test_maybe_update_agent_when_deactivated() {
        let registry = registry_with_one_connection();
        let config = UpdaterConfig {
            activated: false,
            ..some_config().unwrap()
        };

        assert!(!updater(Some(config), some_agent_info()).handle_update_cycle(&registry.registry));
    }

    thread_local! {
        static LOGGED: RefCell<Vec<String>> = const { RefCell::new(Vec::new()) };
    }

    /// Collects per thread, because the tests of this binary share one logger.
    struct ThreadLog;

    impl log::Log for ThreadLog {
        fn enabled(&self, _metadata: &log::Metadata) -> bool {
            true
        }

        fn log(&self, record: &log::Record) {
            LOGGED.with_borrow_mut(|logged| logged.push(record.args().to_string()));
        }

        fn flush(&self) {}
    }

    fn logged_by(action: impl FnOnce()) -> Vec<String> {
        // Fails when an earlier test has installed the logger already.
        let _ = log::set_logger(&ThreadLog);
        log::set_max_level(log::LevelFilter::Info);
        LOGGED.take();
        action();
        LOGGED.take()
    }

    /// The system tests in non-free/nonfree_tests/system/agent_updates wait for this
    /// line (DAEMON_SKIPPED_LOG). A skipped cycle leaves no other trace.
    #[test]
    fn test_maybe_update_agent_without_config_logs_the_skip() {
        let registry = registry_with_one_connection();
        let updater = updater(None, some_agent_info());

        let logged = logged_by(|| {
            updater.handle_update_cycle(&registry.registry);
        });

        assert!(
            logged.contains(&String::from(
                "Skipping the agent update: automatic agent updates are deactivated"
            )),
            "{logged:?}"
        );
    }

    /// CMK-39502: the daemon runs the cycle on a host without an update source
    /// whose Python updater was registered, so that the cycle migrates it.
    #[test]
    fn test_maybe_update_agent_without_a_source_migrates() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);

        assert!(updater_in(&dir, UpdateState::default())
            .handle_update_cycle(&registry_with_one_connection().registry));
    }

    /// CMK-39502: with automatic updates deactivated, the daemon migrates
    /// nothing either.
    #[test]
    fn test_maybe_update_agent_when_deactivated_does_not_migrate() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let updater = Updater {
            config: ConfigLoadOutcome::Loaded(UpdaterConfig {
                activated: false,
                ..some_config().unwrap()
            }),
            ..updater_in(&dir, UpdateState::default())
        };

        assert!(!updater.handle_update_cycle(&registry_with_one_connection().registry));
    }

    /// The parts of a status request a test looks at, owned: the body borrows
    /// the updater's artifacts and does not outlive the call.
    struct RecordedRequest {
        url: String,
        uuid: String,
        platform: String,
        installed_aghash: String,
        last_error: Option<String>,
    }

    /// The parts of a download request a test looks at.
    struct RecordedDownload {
        url: String,
        uuid: String,
        platform: String,
        aghash: String,
    }

    /// Fake Site with a canned status and package, and remembers what it was asked.
    struct TestApi {
        response: agent_receiver_api::UpdateStatusResponse,
        request: RefCell<Option<RecordedRequest>>, // internally mutable
        download: RefCell<Option<RecordedDownload>>, // internally mutable
    }

    impl TestApi {
        fn new(target: Option<&str>) -> Self {
            Self::answering(offered(target))
        }

        fn unsigned(target: &str) -> Self {
            Self::answering(unsigned(target))
        }

        /// A site that offers `target` with the certificate this host trusts,
        /// but a signature that does not match the package.
        fn badly_signed(target: &str) -> Self {
            Self::answering(UpdateStatusResponse {
                target_agent: Some(TargetAgent {
                    aghash: target.parse().unwrap(),
                    signatures: vec![agent_receiver_api::AgentSignature {
                        signature: BASE64.encode([0_u8; RSA_SIGNATURE_LEN]),
                        ..SITE_SIGNATURE.clone()
                    }],
                }),
            })
        }

        fn answering(response: agent_receiver_api::UpdateStatusResponse) -> Self {
            Self {
                response,
                request: RefCell::new(None),
                download: RefCell::new(None),
            }
        }

        /// The request of the one call made, consumed by the assertions.
        fn request(&self) -> RecordedRequest {
            self.request
                .borrow_mut()
                .take()
                .expect("no request was made")
        }

        /// The download of the one call made, if the updater made one at all.
        fn download(&self) -> Option<RecordedDownload> {
            self.download.borrow_mut().take()
        }
    }

    impl agent_receiver_api::AgentUpdate for TestApi {
        fn update_status(
            &self,
            base_url: &reqwest::Url,
            connection: &TrustedConnection,
            body: &agent_receiver_api::UpdateStatusBody<'_>,
        ) -> Result<UpdateStatusResponse, ApiError> {
            *self.request.borrow_mut() = Some(RecordedRequest {
                url: base_url.to_string(),
                uuid: connection.uuid.to_string(),
                platform: String::from(body.platform),
                installed_aghash: String::from(body.installed_aghash.as_str()),
                last_error: body.last_error.map(String::from),
            });
            Ok(self.response.clone())
        }

        fn download_agent(
            &self,
            base_url: &reqwest::Url,
            connection: &TrustedConnection,
            body: &agent_receiver_api::AgentDownloadBody<'_>,
        ) -> AnyhowResult<agent_receiver_api::AgentPackageStream, agent_receiver_api::ApiError>
        {
            *self.download.borrow_mut() = Some(RecordedDownload {
                url: base_url.to_string(),
                uuid: connection.uuid.to_string(),
                platform: String::from(body.platform),
                aghash: String::from(body.aghash.as_str()),
            });
            Ok(PACKAGE.into())
        }
    }

    /// A site that cannot be reached.
    struct UnreachableApi;

    impl agent_receiver_api::AgentUpdate for UnreachableApi {
        fn update_status(
            &self,
            _base_url: &reqwest::Url,
            _connection: &TrustedConnection,
            _body: &agent_receiver_api::UpdateStatusBody<'_>,
        ) -> Result<UpdateStatusResponse, ApiError> {
            Err(ApiError::Communication(Error::msg("connection refused")))
        }

        fn download_agent(
            &self,
            _base_url: &reqwest::Url,
            _connection: &TrustedConnection,
            _body: &agent_receiver_api::AgentDownloadBody<'_>,
        ) -> Result<agent_receiver_api::AgentPackageStream, ApiError> {
            Err(ApiError::Communication(Error::msg("connection refused")))
        }
    }

    /// A site that refuses one of the two requests with a status code, and
    /// answers the other one as [`TestApi`] does for [`TARGET_HASH`].
    struct RefusingApi {
        status: Option<Refusal>,
        download: Option<Refusal>,
    }

    #[derive(Clone, Copy)]
    enum Refusal {
        Status(http::StatusCode),
        /// The statement of a Community site.
        NoAgentUpdates,
    }

    impl RefusingApi {
        fn status(code: http::StatusCode) -> Self {
            Self {
                status: Some(Refusal::Status(code)),
                download: None,
            }
        }

        fn download(code: http::StatusCode) -> Self {
            Self {
                status: None,
                download: Some(Refusal::Status(code)),
            }
        }

        fn status_without_agent_updates() -> Self {
            Self {
                status: Some(Refusal::NoAgentUpdates),
                download: None,
            }
        }

        fn download_without_agent_updates() -> Self {
            Self {
                status: None,
                download: Some(Refusal::NoAgentUpdates),
            }
        }
    }

    fn refused(refusal: Refusal) -> ApiError {
        match refusal {
            Refusal::Status(status) => ApiError::ResponseStatus { status, body: None },
            Refusal::NoAgentUpdates => ApiError::stating_no_agent_updates("community_edition"),
        }
    }

    impl agent_receiver_api::AgentUpdate for RefusingApi {
        fn update_status(
            &self,
            _base_url: &reqwest::Url,
            _connection: &TrustedConnection,
            _body: &agent_receiver_api::UpdateStatusBody<'_>,
        ) -> Result<UpdateStatusResponse, ApiError> {
            match self.status {
                Some(refusal) => Err(refused(refusal)),
                None => Ok(offered(Some(TARGET_HASH))),
            }
        }

        fn download_agent(
            &self,
            _base_url: &reqwest::Url,
            _connection: &TrustedConnection,
            _body: &agent_receiver_api::AgentDownloadBody<'_>,
        ) -> AnyhowResult<agent_receiver_api::AgentPackageStream, agent_receiver_api::ApiError>
        {
            match self.download {
                Some(refusal) => Err(refused(refusal)),
                None => Ok(PACKAGE.into()),
            }
        }
    }

    /// The status of a site that has `target` for this host, signed with the
    /// certificate [`config_trusting_the_signer`] configures.
    fn offered(target: Option<&str>) -> UpdateStatusResponse {
        UpdateStatusResponse {
            target_agent: target.map(|hash| TargetAgent {
                aghash: hash.parse().unwrap(),
                signatures: vec![SITE_SIGNATURE.clone()],
            }),
        }
    }

    /// The status of a site that has `target` for this host and signed nothing,
    /// which is what a site whose bakery has no signature key answers.
    fn unsigned(target: &str) -> UpdateStatusResponse {
        UpdateStatusResponse {
            target_agent: Some(TargetAgent {
                aghash: target.parse().unwrap(),
                signatures: vec![],
            }),
        }
    }

    /// The signature of [`PACKAGE`] as the site delivers it with the status.
    ///
    /// Made once: generating the RSA key dominates the runtime of these tests.
    /// Which signatures verification accepts is covered in [`super::verification`];
    /// here one that passes is all that is needed.
    static SITE_SIGNATURE: LazyLock<agent_receiver_api::AgentSignature> = LazyLock::new(|| {
        use rsa::pkcs1v15::SigningKey;
        use rsa::pkcs8::EncodePrivateKey;
        use rsa::signature::{SignatureEncoding, Signer};
        use sha2::Sha256;

        let key = rsa::RsaPrivateKey::new(&mut rand::thread_rng(), 2048).unwrap();
        let key_pair = rcgen::KeyPair::from_pkcs8_der_and_sign_algo(
            &rustls::pki_types::PrivatePkcs8KeyDer::from(key.to_pkcs8_der().unwrap().as_bytes()),
            &rcgen::PKCS_RSA_SHA256,
        )
        .unwrap();
        let mut params = rcgen::CertificateParams::default();
        params
            .distinguished_name
            .push(rcgen::DnType::CommonName, "agent package signer");
        let certificate = params.self_signed(&key_pair).unwrap();
        agent_receiver_api::AgentSignature {
            certificate: pem_rfc7468::encode_string(
                "CERTIFICATE",
                pem_rfc7468::LineEnding::LF,
                certificate.der(),
            )
            .unwrap(),
            signature: BASE64.encode(SigningKey::<Sha256>::new(key).sign(PACKAGE).to_bytes()),
        }
    });

    /// An updater whose last update attempt ended in `last_error`.
    fn updater_after(last_error: Option<&str>) -> Updater {
        Updater {
            state: UpdateState {
                source: Some(some_source()),
                last_error: last_error.map(String::from),
                ..Default::default()
            },
            ..updater(some_config(), some_agent_info())
        }
    }

    impl Updater {
        /// The status request and the fetch of a cycle, without recording the
        /// answer in between.
        fn ask_and_fetch(
            &self,
            registry: &Registry,
            api: &impl agent_receiver_api::AgentUpdate,
            signature: SignatureCheck,
        ) -> AnyhowResult<FetchOutcome<Spooled>> {
            self.fetch_update(
                self.ask_update_source(registry, api, signature)?,
                api,
                signature,
            )
        }
    }

    #[test]
    fn test_request_update_status_reports_the_installed_hash_and_the_last_error() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let api = TestApi::new(Some(TARGET_HASH));

        updater_after(Some("boom"))
            .request_update_status(&api, &selected)
            .unwrap();

        let request = api.request();
        assert_eq!(request.url, "https://server:8000/site");
        assert_eq!(request.uuid, CONNECTION_UUID);
        assert_eq!(request.platform, "linux_deb");
        assert_eq!(request.installed_aghash, INSTALLED_HASH);
        assert_eq!(request.last_error.unwrap(), "boom");
    }

    #[test]
    fn test_request_update_status_after_a_successful_cycle_reports_no_error() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let api = TestApi::new(None);

        updater_after(None)
            .request_update_status(&api, &selected)
            .unwrap();

        assert!(api.request().last_error.is_none());
    }

    /// The state file may hold an arbitrarily long error; the site gets a
    /// bounded one.
    #[test]
    fn test_request_update_status_truncates_a_long_last_error() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let api = TestApi::new(None);
        // Two bytes per character: truncating by byte would split one.
        let last_error = "ä".repeat(LAST_ERROR_MAX_LEN + 10);

        updater_after(Some(&last_error))
            .request_update_status(&api, &selected)
            .unwrap();

        assert_eq!(
            api.request().last_error.unwrap().chars().count(),
            LAST_ERROR_MAX_LEN
        );
    }

    #[test]
    fn test_request_update_status_keeps_a_short_last_error_whole() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let api = TestApi::new(None);
        let last_error = "e".repeat(LAST_ERROR_MAX_LEN);

        updater_after(Some(&last_error))
            .request_update_status(&api, &selected)
            .unwrap();

        assert_eq!(api.request().last_error.unwrap(), last_error);
    }

    #[test]
    fn test_request_update_status_parses_the_offered_package() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();

        let UpdateAvailabilityStatus::Available(status) = updater_after(None)
            .request_update_status(&TestApi::new(Some(TARGET_HASH)), &selected)
            .unwrap()
        else {
            panic!("expected the site to answer");
        };

        assert_eq!(status.target_agent.unwrap().aghash.as_str(), TARGET_HASH);
    }

    #[test]
    fn test_request_update_status_parses_a_site_without_a_package() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();

        let UpdateAvailabilityStatus::Available(status) = updater_after(None)
            .request_update_status(&TestApi::new(None), &selected)
            .unwrap()
        else {
            panic!("expected the site to answer");
        };

        assert!(status.target_agent.is_none());
    }

    #[test]
    fn test_request_update_status_without_agent_info() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();

        let error = updater(some_config(), None)
            .request_update_status(&TestApi::new(None), &selected)
            .unwrap_err();

        assert!(error.to_string().contains("info of the installed agent"));
    }

    #[test]
    fn test_request_update_status_names_the_site_that_did_not_answer() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();

        let error = updater_after(None)
            .request_update_status(&UnreachableApi, &selected)
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Agent update status request to server/site failed"
        );
    }

    #[test]
    fn test_check_reports_a_package_that_is_not_installed() {
        let registry = registry_with_one_connection();

        let outcome = updater_after(None)
            .check(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::UpdateAvailable {
                target: TARGET_HASH.parse().unwrap(),
                installed: INSTALLED_HASH.parse().unwrap(),
            }
        );
    }

    #[test]
    fn test_check_reports_the_installed_package() {
        let registry = registry_with_one_connection();

        let outcome = updater_after(None)
            .check(&registry.registry, &TestApi::new(Some(INSTALLED_HASH)))
            .unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::UpToDate(INSTALLED_HASH.parse().unwrap())
        );
    }

    #[test]
    fn test_check_reports_a_site_without_a_package() {
        let registry = registry_with_one_connection();

        let outcome = updater_after(None)
            .check(&registry.registry, &TestApi::new(None))
            .unwrap();

        assert_eq!(outcome, CheckOutcome::NoPackage);
    }

    /// Nothing is asked when nothing may be updated, and the site is left
    /// alone - the updater does not even open a connection.
    #[test]
    fn test_check_without_a_connection_asks_nobody() {
        let registry = TestRegistry::new();
        let api = TestApi::new(Some(TARGET_HASH));

        let outcome = updater_after(None).check(&registry.registry, &api).unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::NotPossible(Obstacle::SourceNotRegistered(some_source().uuid))
        );
        assert!(api.request.borrow().is_none());
    }

    /// TC-AU-078: without a recorded source, the check asks no site.
    #[test]
    fn test_check_without_a_recorded_source_asks_nobody() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));

        let outcome = updater(some_config(), some_agent_info())
            .check(&registry.registry, &api)
            .unwrap();

        assert_eq!(outcome, CheckOutcome::NotPossible(Obstacle::NoSource));
        assert!(api.request.borrow().is_none());
    }

    /// TC-AU-079: once the site answered 501, the source gets no more requests.
    #[test]
    fn test_check_with_an_unavailable_source_asks_nobody() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));
        let updater = Updater {
            state: UpdateState {
                source: Some(UpdateSource {
                    no_agent_updates: Some(NoAgentUpdates::CommunityEdition),
                    ..some_source()
                }),
                ..Default::default()
            },
            ..updater(some_config(), some_agent_info())
        };

        let outcome = updater.check(&registry.registry, &api).unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::NotPossible(Obstacle::NoAgentUpdates {
                site_id: SOURCE_SITE.parse().unwrap(),
                reason: NoAgentUpdates::CommunityEdition,
            })
        );
        assert!(api.request.borrow().is_none());
    }

    /// TC-AU-078: another registered connection does not stand in for a source
    /// whose own connection is gone.
    #[test]
    fn test_check_whose_source_connection_is_gone_asks_nobody() {
        let registry = registry_with_the_connections_of(&[(OTHER_SITE, &other_source())]);
        let api = TestApi::new(Some(TARGET_HASH));

        let outcome = updater_with_source(some_config(), some_agent_info())
            .check(&registry.registry, &api)
            .unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::NotPossible(Obstacle::SourceNotRegistered(some_source().uuid))
        );
        assert!(api.request.borrow().is_none());
    }

    /// TC-AU-079: a 501 makes the check report the source unavailable.
    #[test]
    fn test_check_reports_a_site_without_agent_updates() {
        let registry = registry_with_one_connection();

        let outcome = updater_after(None)
            .check(
                &registry.registry,
                &RefusingApi::status_without_agent_updates(),
            )
            .unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::SourceUnavailable {
                site_id: SOURCE_SITE.parse().unwrap(),
                reason: NoAgentUpdates::CommunityEdition,
            }
        );
    }

    /// A host that may not update itself can still be asked what it would
    /// update to: an admin wants to see that before activating anything.
    #[test]
    fn test_check_when_deactivated_asks_the_site_anyway() {
        let registry = registry_with_one_connection();
        let config = UpdaterConfig {
            activated: false,
            ..some_config().unwrap()
        };

        let outcome = updater_with_source(Some(config), some_agent_info())
            .check(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        assert_eq!(
            outcome,
            CheckOutcome::UpdateAvailable {
                target: TARGET_HASH.parse().unwrap(),
                installed: INSTALLED_HASH.parse().unwrap(),
            }
        );
    }

    #[test]
    fn test_check_when_not_operational() {
        let registry = registry_with_one_connection();

        let outcome = updater(some_config(), None)
            .check(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        assert!(matches!(
            outcome,
            CheckOutcome::NotPossible(Obstacle::NotOperational(_))
        ));
    }

    #[test]
    fn test_check_sends_no_request_without_an_update_configuration() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));

        let outcome = updater_with_source(None, some_agent_info())
            .check(&registry.registry, &api)
            .unwrap();

        assert!(matches!(
            outcome,
            CheckOutcome::NotPossible(Obstacle::NotOperational(_))
        ));
        assert!(api.request.borrow().is_none());
    }

    #[test]
    fn test_check_names_the_site_that_did_not_answer() {
        let registry = registry_with_one_connection();

        let error = updater_after(None)
            .check(&registry.registry, &UnreachableApi)
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Agent update status request to server/site failed"
        );
    }

    /// The package [`offered`] carries, for the functions that take it alone.
    fn target_agent(status: &UpdateStatusResponse) -> &TargetAgent {
        status.target_agent.as_ref().unwrap()
    }

    #[test]
    fn test_offered_update_is_a_package_that_is_not_installed() {
        let status = offered(Some(TARGET_HASH));

        let offered = updater_after(None).offered_update(&status).unwrap();

        assert_eq!(offered, OfferedUpdate::Due(target_agent(&status)));
    }

    #[test]
    fn test_offered_update_when_the_offered_package_is_the_installed_one() {
        let status = offered(Some(INSTALLED_HASH));

        assert_eq!(
            updater_after(None).offered_update(&status).unwrap(),
            OfferedUpdate::UpToDate(INSTALLED_HASH.parse().unwrap())
        );
    }

    #[test]
    fn test_offered_update_without_an_offered_package() {
        let status = offered(None);

        assert_eq!(
            updater_after(None).offered_update(&status).unwrap(),
            OfferedUpdate::NoPackage
        );
    }

    #[test]
    fn test_offered_update_without_agent_info() {
        let status = offered(Some(TARGET_HASH));

        let error = updater(some_config(), None)
            .offered_update(&status)
            .unwrap_err();

        assert!(error.to_string().contains("info of the installed agent"));
    }

    #[test]
    fn test_a_download_fetches_the_offered_package() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let api = TestApi::new(None);
        let status = offered(Some(TARGET_HASH));

        let updater = updater_after(None);
        let PackageDownload::Started(download) = updater
            .start_download(&api, &selected, target_agent(&status))
            .unwrap()
        else {
            panic!("expected the site to deliver the package");
        };
        let package = updater
            .read_package(download, &selected, target_agent(&status))
            .unwrap();

        assert_eq!(package.hash.as_str(), TARGET_HASH);
        assert_eq!(package.platform, "linux_deb");
        assert_eq!(package.bytes, PACKAGE);
        let download = api.download().unwrap();
        assert_eq!(download.url, "https://server:8000/site");
        assert_eq!(download.uuid, CONNECTION_UUID);
        assert_eq!(download.platform, "linux_deb");
        assert_eq!(download.aghash, TARGET_HASH);
    }

    #[test]
    fn test_start_download_without_agent_info() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let status = offered(Some(TARGET_HASH));

        let error = updater(some_config(), None)
            .start_download(&TestApi::new(None), &selected, target_agent(&status))
            .unwrap_err();

        assert!(error.to_string().contains("info of the installed agent"));
    }

    #[test]
    fn test_start_download_names_the_package_and_the_site_that_failed() {
        let registry = registry_with_one_connection();
        let selected = connection::select(&registry.registry, some_source().uuid).unwrap();
        let status = offered(Some(TARGET_HASH));

        let error = updater_after(None)
            .start_download(&UnreachableApi, &selected, target_agent(&status))
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Agent update download of fedcba9876543210 from server/site failed"
        );
    }

    #[test]
    fn test_a_signed_package_this_host_trusts_is_verifiable() {
        let blocks =
            updater(config_trusting_the_signer(), some_agent_info()).signature_key_blocks();
        let status = offered(Some(TARGET_HASH));

        assert!(ensure_verifiable(
            target_agent(&status),
            &verification::certificates(&blocks),
            Path::new(CONFIG_FILE),
        )
        .is_ok());
    }

    #[test]
    fn test_an_unsigned_package_is_not_verifiable() {
        let blocks =
            updater(config_trusting_the_signer(), some_agent_info()).signature_key_blocks();
        let status = unsigned(TARGET_HASH);

        let error = ensure_verifiable(
            target_agent(&status),
            &verification::certificates(&blocks),
            Path::new(CONFIG_FILE),
        )
        .unwrap_err();

        assert_eq!(
            error.to_string(),
            "The site offers the agent package fedcba9876543210 but has not signed it"
        );
    }

    /// CMK-43247: the message names the file and the setting, so that nobody
    /// looks for the cause in the agent updater rule of the site.
    #[test]
    fn test_a_package_is_not_verifiable_without_a_readable_signature_key() {
        let status = offered(Some(TARGET_HASH));

        let error =
            ensure_verifiable(target_agent(&status), &[], Path::new(CONFIG_FILE)).unwrap_err();

        assert_eq!(
            error.to_string(),
            "No signature_keys entry of \"cmk-agent-ctl-update.toml\" is a certificate, \
             so this host cannot verify an agent package. Re-install the baked agent package."
        );
    }

    /// The host has a key, the site signed with another: nothing the download
    /// could add would make the package verifiable.
    #[test]
    fn test_a_package_signed_by_a_stranger_is_not_verifiable() {
        let blocks =
            updater(config_trusting_a_stranger(), some_agent_info()).signature_key_blocks();
        let status = offered(Some(TARGET_HASH));

        let error = ensure_verifiable(
            target_agent(&status),
            &verification::certificates(&blocks),
            Path::new(CONFIG_FILE),
        )
        .unwrap_err();

        assert_eq!(
            error.to_string(),
            "The site signed the agent package fedcba9876543210 with no certificate \
             this host trusts"
        );
    }

    #[test]
    fn test_fetch_update_spools_the_package_the_site_offers() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::new(Some(TARGET_HASH)),
                SignatureCheck::Required,
            )
            .unwrap();

        let FetchOutcome::Due(Spooled {
            hash,
            path,
            signature,
        }) = outcome
        else {
            panic!("expected a spooled package, got {outcome:?}");
        };
        assert_eq!(signature, SignatureCheck::Required);
        assert_eq!(hash.as_str(), TARGET_HASH);
        assert_eq!(
            path,
            dir.path().join(PACKAGE_DIR).join("fedcba9876543210.deb")
        );
        assert_eq!(fs::read(&path).unwrap(), PACKAGE);
    }

    /// An updater in `dir` with the update source of
    /// [`registry_with_one_connection`], trusting the test site's signer, whose
    /// install step listens at `socket`.
    #[cfg(unix)]
    fn installing_through(dir: &tempfile::TempDir, socket: Option<PathBuf>) -> WritableUpdater {
        let mut updater = writable_in(
            dir,
            UpdateState {
                source: Some(some_source()),
                ..Default::default()
            },
        );
        updater.updater.config = ConfigLoadOutcome::Loaded(UpdaterConfig {
            installer_socket: socket,
            ..config_trusting_the_signer().unwrap()
        });
        updater
    }

    #[cfg(unix)]
    impl WritableUpdater {
        fn ask_and_install(
            &mut self,
            registry: &Registry,
            api: &impl agent_receiver_api::AgentUpdate,
        ) -> AnyhowResult<FetchOutcome<Installation>> {
            let answer = self.ask_update_source(registry, api, SignatureCheck::Required)?;
            self.fetch_and_install(answer, api, SignatureCheck::Required)
        }
    }

    #[cfg(unix)]
    #[test]
    fn test_fetch_and_install_streams_the_package_to_the_installer() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let (socket, installer) =
            install::fake::installer(dir.path(), install::fake::accepted(), None, || {});
        let mut updater = installing_through(&dir, Some(socket));

        updater
            .ask_and_install(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        let conversation = installer.join().unwrap();
        assert_eq!(
            conversation.request,
            install::InstallRequest {
                aghash: TARGET_HASH.parse().unwrap(),
                platform: String::from("linux_deb"),
                size: PACKAGE.len() as u64,
                signatures: vec![SITE_SIGNATURE.clone()],
            }
        );
        assert_eq!(conversation.package, PACKAGE);
        assert!(conversation.install);
    }

    /// The installation may end this process, so the note has to be on disk
    /// before the install step starts.
    #[cfg(unix)]
    #[test]
    fn test_fetch_and_install_saves_the_pending_hash_before_the_installation() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let state_path = dir.path().join(STATE_FILE);
        let (pending_tx, pending_rx) = std::sync::mpsc::channel();
        let (socket, _installer) =
            install::fake::installer(dir.path(), install::fake::accepted(), None, move || {
                pending_tx
                    .send(UpdateState::load(&state_path).unwrap().pending_hash)
                    .unwrap();
            });
        let mut updater = installing_through(&dir, Some(socket));

        updater
            .ask_and_install(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        assert_eq!(pending_rx.recv().unwrap().as_deref(), Some(TARGET_HASH));
    }

    #[cfg(unix)]
    #[test]
    fn test_fetch_and_install_reports_what_the_installer_sent() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let failed = || install::InstallResult {
            aghash: TARGET_HASH.parse().unwrap(),
            success: false,
            error: Some(String::from("Installing failed, exit status: 1")),
            finished: 1_760_000_000,
        };
        let (socket, _installer) =
            install::fake::installer(dir.path(), install::fake::accepted(), Some(failed()), || {});
        let mut updater = installing_through(&dir, Some(socket));

        let outcome = updater
            .ask_and_install(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::Due(Installation::Installed {
                hash: TARGET_HASH.parse().unwrap(),
                result: Some(failed()),
            })
        );
    }

    /// A refused package is known at once and leaves nothing for the next
    /// cycle to settle.
    #[cfg(unix)]
    #[test]
    fn test_fetch_and_install_reports_a_refusal() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let (socket, installer) = install::fake::installer(
            dir.path(),
            install::fake::refused("no signature matches"),
            None,
            || {},
        );
        let mut updater = installing_through(&dir, Some(socket));

        let error = updater
            .ask_and_install(&registry.registry, &TestApi::new(Some(TARGET_HASH)))
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "The installer refused agent package fedcba9876543210: no signature matches"
        );
        assert_eq!(updater.state.pending_hash, None);
        assert!(!installer.join().unwrap().install);
    }

    /// CMK-41888: the installer may still finish, so the pending installation
    /// stays for the next run to settle.
    #[cfg(unix)]
    #[test]
    fn test_an_installer_that_timed_out_was_reached() {
        let timed_out = Err(anyhow::Error::new(install::InstallTimeout {
            socket: PathBuf::from("/run/cmk-agent-installer.sock"),
            timeout: install::INSTALL_TIMEOUT,
        }));

        assert!(reached_the_installer(&timed_out));
    }

    #[cfg(unix)]
    #[test]
    fn test_an_installer_that_got_no_install_line_was_not_reached() {
        let not_told = Err(anyhow::anyhow!(
            "Cannot tell the installer to install the package"
        ));

        assert!(!reached_the_installer(&not_told));
    }

    #[cfg(unix)]
    #[test]
    fn test_fetch_and_install_without_an_installer_socket_downloads_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));
        let mut updater = installing_through(&dir, None);

        let outcome = updater.ask_and_install(&registry.registry, &api).unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::Due(Installation::NoInstaller(TARGET_HASH.parse().unwrap()))
        );
        assert!(api.download().is_none());
    }

    #[test]
    fn test_fetch_update_when_the_site_offers_the_installed_package() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::new(Some(INSTALLED_HASH)),
                SignatureCheck::Required,
            )
            .unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::UpToDate(INSTALLED_HASH.parse().unwrap())
        );
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    #[test]
    fn test_fetch_update_without_a_package() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::new(None),
                SignatureCheck::Required,
            )
            .unwrap();

        assert_eq!(outcome, FetchOutcome::NoPackage);
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    #[test]
    fn test_fetch_update_when_not_operational() {
        let registry = registry_with_one_connection();

        let outcome = updater(some_config(), None)
            .ask_and_fetch(
                &registry.registry,
                &TestApi::new(Some(TARGET_HASH)),
                SignatureCheck::Required,
            )
            .unwrap();

        assert!(matches!(
            outcome,
            FetchOutcome::NotPossible(Obstacle::NotOperational(_))
        ));
    }

    /// `check` and the update cycle both ask through `ask_update_source`.
    #[test]
    fn test_no_request_is_sent_without_an_update_configuration() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));

        let answer = updater_with_source(None, some_agent_info())
            .ask_update_source(&registry.registry, &api, SignatureCheck::Required)
            .unwrap();

        assert!(matches!(
            answer,
            SourceAnswer::NotPossible(Obstacle::NotOperational(_))
        ));
        assert!(api.request.borrow().is_none());
    }

    /// CMK-43247: a configuration that can verify nothing stops the run
    /// before the site is asked, so the admin reads the reason instead of an
    /// update that silently stays behind.
    #[test]
    fn test_no_request_is_sent_without_a_signature_key() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));

        let answer = updater_with_source(config_without_signature_keys(), some_agent_info())
            .ask_update_source(&registry.registry, &api, SignatureCheck::Required)
            .unwrap();

        assert!(matches!(
            answer,
            SourceAnswer::NotPossible(Obstacle::NotOperational(_))
        ));
        assert!(api.request.borrow().is_none());
    }

    /// `--skip-signatures` asks for a package nobody has to vouch for, so the
    /// host that has no signature key at all is exactly the one it serves.
    #[test]
    fn test_a_run_that_skips_signatures_asks_without_a_signature_key() {
        let registry = registry_with_one_connection();
        let api = TestApi::new(Some(TARGET_HASH));

        let answer = updater_with_source(config_without_signature_keys(), some_agent_info())
            .ask_update_source(&registry.registry, &api, SignatureCheck::Skip)
            .unwrap();

        assert!(matches!(answer, SourceAnswer::Answered { .. }));
        assert!(api.request.borrow().is_some());
    }

    /// The pre-check refuses before the transfer, so the site is never asked
    /// for the package.
    #[test]
    fn test_fetch_update_does_not_download_an_unsigned_package() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);
        let api = TestApi::unsigned(TARGET_HASH);

        let error = updater
            .ask_and_fetch(&registry.registry, &api, SignatureCheck::Required)
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "The site offers the agent package fedcba9876543210 but has not signed it"
        );
        assert!(api.download().is_none());
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    /// The pre-check lets a package through on the certificate alone, so
    /// verification is still what rejects a signature that does not match.
    #[test]
    fn test_fetch_update_rejects_a_package_the_signature_does_not_match() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);
        let api = TestApi::badly_signed(TARGET_HASH);

        let error = updater
            .ask_and_fetch(&registry.registry, &api, SignatureCheck::Required)
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Could not verify the signature of this package"
        );
        assert!(api.download().is_some());
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    /// What `--skip-signatures` is for: the site offers a package nobody
    /// signed, and it is spooled anyway. A host that carries no signature key
    /// at all gets this far too, see
    /// [`test_a_run_that_skips_signatures_asks_without_a_signature_key`].
    #[test]
    fn test_fetch_update_spools_an_unsigned_package_when_asked_to_skip() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = Updater {
            package_dir: dir.path().join(PACKAGE_DIR),
            ..updater_with_source(some_config(), some_agent_info())
        };

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::unsigned(TARGET_HASH),
                SignatureCheck::Skip,
            )
            .unwrap();

        let FetchOutcome::Due(Spooled {
            hash,
            path,
            signature,
        }) = outcome
        else {
            panic!("expected a spooled package, got {outcome:?}");
        };
        assert_eq!(signature, SignatureCheck::Skip);
        assert_eq!(hash.as_str(), TARGET_HASH);
        assert_eq!(fs::read(&path).unwrap(), PACKAGE);
    }

    /// Skipping overrides the verification too, not only the pre-check: this
    /// package carries a signature that does not match it.
    #[test]
    fn test_fetch_update_spools_a_badly_signed_package_when_asked_to_skip() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::badly_signed(TARGET_HASH),
                SignatureCheck::Skip,
            )
            .unwrap();

        assert!(matches!(
            outcome,
            FetchOutcome::Due(Spooled {
                signature: SignatureCheck::Skip,
                ..
            })
        ));
    }

    /// Skipping says nothing about which package is due: an up-to-date host
    /// still fetches nothing.
    #[test]
    fn test_fetch_update_skipping_still_fetches_nothing_when_up_to_date() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();
        let updater = updater_spooling_into(&dir);

        let outcome = updater
            .ask_and_fetch(
                &registry.registry,
                &TestApi::new(Some(INSTALLED_HASH)),
                SignatureCheck::Skip,
            )
            .unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::UpToDate(INSTALLED_HASH.parse().unwrap())
        );
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    /// TC-AU-006: a site that does not answer at all is an error like any other.
    #[test]
    fn test_fetch_update_names_the_site_that_did_not_answer() {
        let registry = registry_with_one_connection();

        let error = updater_with_source(some_config(), some_agent_info())
            .ask_and_fetch(
                &registry.registry,
                &UnreachableApi,
                SignatureCheck::Required,
            )
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Agent update status request to server/site failed"
        );
    }

    /// TC-AU-079: a 501 makes the fetch report the source unavailable.
    #[test]
    fn test_fetch_update_reports_a_site_without_agent_updates() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();

        let outcome = updater_spooling_into(&dir)
            .ask_and_fetch(
                &registry.registry,
                &RefusingApi::status_without_agent_updates(),
                SignatureCheck::Required,
            )
            .unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::SourceUnavailable {
                site_id: SOURCE_SITE.parse().unwrap(),
                reason: NoAgentUpdates::CommunityEdition,
            }
        );
    }

    /// TC-AU-079: the site may stop serving agent updates between the status
    /// request and the download.
    #[test]
    fn test_fetch_update_reports_a_site_that_stopped_serving_the_download() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();

        let outcome = updater_spooling_into(&dir)
            .ask_and_fetch(
                &registry.registry,
                &RefusingApi::download_without_agent_updates(),
                SignatureCheck::Required,
            )
            .unwrap();

        assert_eq!(
            outcome,
            FetchOutcome::SourceUnavailable {
                site_id: SOURCE_SITE.parse().unwrap(),
                reason: NoAgentUpdates::CommunityEdition,
            }
        );
    }

    /// A 409 is no failure: the site baked a newer package in between, and the
    /// next status request names it.
    #[test]
    fn test_fetch_update_reports_a_package_the_site_replaced() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();

        let outcome = updater_spooling_into(&dir)
            .ask_and_fetch(
                &registry.registry,
                &RefusingApi::download(http::StatusCode::CONFLICT),
                SignatureCheck::Required,
            )
            .unwrap();

        assert_eq!(outcome, FetchOutcome::Superseded);
        assert!(!dir.path().join(PACKAGE_DIR).exists());
    }

    /// TC-AU-006: a 404 may be temporary, so it is an error like any other.
    #[test]
    fn test_fetch_update_fails_on_a_404() {
        let dir = tempfile::TempDir::new().unwrap();
        let registry = registry_with_one_connection();

        let error = updater_spooling_into(&dir)
            .ask_and_fetch(
                &registry.registry,
                &RefusingApi::status(http::StatusCode::NOT_FOUND),
                SignatureCheck::Required,
            )
            .unwrap_err();

        assert_eq!(
            error.to_string(),
            "Agent update status request to server/site failed"
        );
    }

    /// A downloaded package of `platform`, as the site delivered it.
    fn downloaded(platform: &str) -> UpdatePackage {
        UpdatePackage {
            hash: TARGET_HASH.parse().unwrap(),
            platform: String::from(platform),
            bytes: PACKAGE.to_vec(),
        }
    }

    /// A downloaded package of `platform`, verified and ready to be saved.
    fn verified(platform: &str) -> VerifiedPackage {
        VerifiedPackage(downloaded(platform))
    }

    #[test]
    fn test_save_package_of_a_deb_host() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = verified("linux_deb").save(dir.path()).unwrap();

        assert_eq!(path, dir.path().join("fedcba9876543210.deb"));
        assert_eq!(fs::read(&path).unwrap(), PACKAGE);
    }

    #[test]
    fn test_save_package_of_an_rpm_host() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = verified("linux_rpm").save(dir.path()).unwrap();

        assert_eq!(path, dir.path().join("fedcba9876543210.rpm"));
    }

    #[test]
    fn test_save_package_of_a_windows_host() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = verified("windows_msi").save(dir.path()).unwrap();

        assert_eq!(path, dir.path().join("fedcba9876543210.msi"));
    }

    #[test]
    fn test_save_package_of_a_platform_without_a_package_format() {
        let dir = tempfile::TempDir::new().unwrap();

        let error = verified("linux_tgz").save(dir.path()).unwrap_err();

        assert_eq!(
            error.to_string(),
            "No agent package format known for the platform \"linux_tgz\""
        );
    }

    /// A package that cannot be named is not written, and does not even bring
    /// the directory it would have gone into into existence.
    #[test]
    fn test_save_package_of_an_unknown_platform_writes_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let package_dir = dir.path().join("update");

        assert!(verified("linux_tgz").save(&package_dir).is_err());

        assert!(!package_dir.exists());
    }

    /// The package directory is part of no package: the first update creates it.
    #[test]
    fn test_save_package_creates_the_package_directory() {
        let dir = tempfile::TempDir::new().unwrap();
        let package_dir = dir.path().join("runtime").join("controller").join("update");

        let path = verified("linux_deb").save(&package_dir).unwrap();

        assert_eq!(path, package_dir.join("fedcba9876543210.deb"));
    }

    #[test]
    fn test_save_package_leaves_no_temporary_file_behind() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = verified("linux_deb").save(dir.path()).unwrap();

        assert!(!tmp_path_for_atomical_save(&path).exists());
    }

    /// The same package is downloaded again after a failed installation.
    #[test]
    fn test_save_package_replaces_a_previous_one() {
        let dir = tempfile::TempDir::new().unwrap();
        write(&dir, "fedcba9876543210.deb", "a stale package");

        let path = verified("linux_deb").save(dir.path()).unwrap();

        assert_eq!(fs::read(&path).unwrap(), PACKAGE);
    }

    #[cfg(unix)]
    #[test]
    fn test_save_package_is_readable_by_the_installer_only() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = verified("linux_deb").save(dir.path()).unwrap();

        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            PACKAGE_FILE_MODE
        );
    }

    #[test]
    fn test_a_verified_package_is_named_verified() {
        assert_eq!(
            verified("linux_deb").to_string(),
            "Verified agent package fedcba9876543210"
        );
    }

    #[test]
    fn test_an_unverified_package_says_so_in_capitals() {
        assert_eq!(
            downloaded("linux_deb").accept_unverified().to_string(),
            "UNVERIFIED agent package fedcba9876543210"
        );
    }

    /// The file an unverified package leaves behind is the same file: only the
    /// method that asks for it, and the line that reports it, differ.
    #[test]
    fn test_save_an_unverified_package() {
        let dir = tempfile::TempDir::new().unwrap();

        let path = downloaded("linux_deb")
            .accept_unverified()
            .save_unverified(dir.path())
            .unwrap();

        assert_eq!(path, dir.path().join("fedcba9876543210.deb"));
        assert_eq!(fs::read(&path).unwrap(), PACKAGE);
    }

    const PYTHON_UPDATER_SECRET: &str = "the-host-secret-of-the-legacy-registration";

    /// The Python updater was registered as `myhost` with the site of
    /// [`registry_with_one_connection`].
    fn write_python_updater_state(dir: &tempfile::TempDir) -> PathBuf {
        write(
            dir,
            PYTHON_UPDATER_STATE_FILE,
            &format!(
                "{{'host_name': 'myhost', 'server': 'server', 'site': 'site', \
                 'host_secret': '{PYTHON_UPDATER_SECRET}', 'protocol': 'https'}}\n"
            ),
        )
    }

    /// Fake sites that have registered the connections of `host_names`, and
    /// answer or refuse the status request. Remember what they were asked.
    #[derive(Default)]
    struct MigrationApi {
        host_names: Vec<(uuid::Uuid, &'static str)>,
        unreachable: Vec<uuid::Uuid>,
        refusal: Option<Refusal>,
        refusals: Vec<(uuid::Uuid, http::StatusCode)>,
        status_bodies: RefCell<Vec<serde_json::Value>>,
        registration_queries: RefCell<usize>,
    }

    impl MigrationApi {
        fn knowing(host_names: &[(&UpdateSource, &'static str)]) -> Self {
            Self {
                host_names: host_names
                    .iter()
                    .map(|(source, host_name)| (source.uuid, *host_name))
                    .collect(),
                ..Default::default()
            }
        }

        fn refusing(self, status: http::StatusCode) -> Self {
            Self {
                refusal: Some(Refusal::Status(status)),
                ..self
            }
        }

        fn without_agent_updates(self) -> Self {
            Self {
                refusal: Some(Refusal::NoAgentUpdates),
                ..self
            }
        }

        fn refusing_through(mut self, source: &UpdateSource, status: http::StatusCode) -> Self {
            self.refusals.push((source.uuid, status));
            self
        }

        fn status_bodies(&self) -> Vec<serde_json::Value> {
            self.status_bodies.borrow().clone()
        }
    }

    impl agent_receiver_api::RegistrationStatusV2 for MigrationApi {
        fn registration_status_v2(
            &self,
            _base_url: &reqwest::Url,
            connection: &TrustedConnection,
        ) -> AnyhowResult<agent_receiver_api::RegistrationStatusV2Response> {
            *self.registration_queries.borrow_mut() += 1;
            if self.unreachable.contains(&connection.uuid) {
                bail!("connection refused");
            }
            Ok(
                match self
                    .host_names
                    .iter()
                    .find(|(uuid, _)| *uuid == connection.uuid)
                {
                    Some((_, host_name)) => {
                        agent_receiver_api::RegistrationStatusV2Response::Registered(
                            agent_receiver_api::RegistrationStatusV2ResponseRegistered {
                                hostname: String::from(*host_name),
                                connection_mode: ConnectionMode::Pull,
                            },
                        )
                    }
                    None => agent_receiver_api::RegistrationStatusV2Response::NotRegistered,
                },
            )
        }
    }

    impl agent_receiver_api::AgentUpdate for MigrationApi {
        fn update_status(
            &self,
            _base_url: &reqwest::Url,
            connection: &TrustedConnection,
            body: &agent_receiver_api::UpdateStatusBody<'_>,
        ) -> Result<UpdateStatusResponse, ApiError> {
            self.status_bodies
                .borrow_mut()
                .push(serde_json::to_value(body).unwrap());
            let refusal = self.refusal.or_else(|| {
                self.refusals
                    .iter()
                    .find(|(uuid, _)| *uuid == connection.uuid)
                    .map(|(_, code)| Refusal::Status(*code))
            });
            match refusal {
                Some(refusal) => Err(refused(refusal)),
                None => Ok(offered(None)),
            }
        }

        fn download_agent(
            &self,
            _base_url: &reqwest::Url,
            _connection: &TrustedConnection,
            _body: &agent_receiver_api::AgentDownloadBody<'_>,
        ) -> AnyhowResult<agent_receiver_api::AgentPackageStream, agent_receiver_api::ApiError>
        {
            unreachable!("the migration downloads nothing")
        }
    }

    fn state_source(updater: &Updater) -> Option<UpdateSource> {
        UpdateState::load_missing_safe(&updater.state_path)
            .unwrap()
            .source
    }

    /// CMK-39502: the connection whose site accepted the proof becomes the
    /// update source.
    #[test]
    fn test_migrate_makes_the_matching_connection_the_source() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let mut updater = writable_in(&dir, UpdateState::default());

        let source = updater
            .migrate(
                &registry_with_one_connection().registry,
                &MigrationApi::knowing(&[(&some_source(), "myhost")]),
            )
            .unwrap();

        assert_eq!(source, Some(some_source()));
        assert_eq!(state_source(&updater), Some(some_source()));
    }

    /// CMK-39502, TC-AU-052: the status request carries the host name and the
    /// proof for the site and the UUID of the connection, never the secret.
    #[test]
    fn test_migrate_sends_the_proof_instead_of_the_secret() {
        let dir = tempfile::TempDir::new().unwrap();
        let state_path = write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost")]);

        writable_in(&dir, UpdateState::default())
            .migrate(&registry_with_one_connection().registry, &api)
            .unwrap();

        let proof = LegacyRegistration::load(&state_path)
            .unwrap()
            .unwrap()
            .migration_proof(
                &crate::site_spec::SiteID::from_str(SOURCE_SITE).unwrap(),
                &some_source().uuid,
            );
        let bodies = api.status_bodies();
        assert_eq!(bodies.len(), 1);
        assert_eq!(
            bodies[0]["legacy_registration"],
            serde_json::json!({"host_name": "myhost", "proof": proof})
        );
        assert!(!bodies[0].to_string().contains(PYTHON_UPDATER_SECRET));
    }

    /// CMK-39502: a host with an update source has nothing to migrate.
    #[test]
    fn test_migrate_with_a_source_asks_nobody() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost")]);
        let mut updater = writable_in(
            &dir,
            UpdateState {
                source: Some(some_source()),
                ..Default::default()
            },
        );

        assert_eq!(
            updater
                .migrate(&registry_with_one_connection().registry, &api)
                .unwrap(),
            None
        );
        assert_eq!(*api.registration_queries.borrow(), 0);
        assert!(api.status_bodies().is_empty());
    }

    /// CMK-39502: a source counts only while the registry holds its connection.
    #[test]
    fn test_migrate_when_the_connection_of_the_source_is_gone() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let mut updater = writable_in(
            &dir,
            UpdateState {
                source: Some(other_source()),
                ..Default::default()
            },
        );

        let source = updater
            .migrate(
                &registry_with_one_connection().registry,
                &MigrationApi::knowing(&[(&some_source(), "myhost")]),
            )
            .unwrap();

        assert_eq!(source, Some(some_source()));
    }

    /// CMK-39502: without a registered Python updater there is nothing to
    /// migrate.
    #[test]
    fn test_migrate_without_a_python_updater() {
        let dir = tempfile::TempDir::new().unwrap();
        let api = MigrationApi::knowing(&[(&some_source(), "myhost")]);

        assert_eq!(
            writable_in(&dir, UpdateState::default())
                .migrate(&registry_with_one_connection().registry, &api)
                .unwrap(),
            None
        );
        assert!(api.status_bodies().is_empty());
    }

    /// CMK-39502: a connection to the server and the site of the Python
    /// updater's registration is the only candidate, although another site
    /// knows the host as well.
    #[test]
    fn test_migrate_through_the_matching_connection_only() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost"), (&other_source(), "myhost")]);
        let registry = registry_with_the_connections_of(&[
            (OTHER_SITE, &other_source()),
            (SOURCE_SITE, &some_source()),
        ]);

        let source = writable_in(&dir, UpdateState::default())
            .migrate(&registry.registry, &api)
            .unwrap();

        assert_eq!(source, Some(some_source()));
        assert_eq!(api.status_bodies().len(), 1);
        assert_eq!(*api.registration_queries.borrow(), 1);
    }

    /// CMK-39502: the site of the matching connection refuses the proof, and no
    /// other site gets it.
    #[test]
    fn test_migrate_through_a_refusing_matching_connection_only() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost"), (&other_source(), "myhost")])
            .refusing_through(&some_source(), http::StatusCode::FORBIDDEN);
        let registry = registry_with_the_connections_of(&[
            (OTHER_SITE, &other_source()),
            (SOURCE_SITE, &some_source()),
        ]);

        assert!(writable_in(&dir, UpdateState::default())
            .migrate(&registry.registry, &api)
            .is_err());
        assert_eq!(api.status_bodies().len(), 1);
    }

    /// CMK-39502: the site of the matching connection does not answer, so the
    /// connection may still be the one, and no other site gets the proof.
    #[test]
    fn test_migrate_without_an_answer_from_the_matching_site() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi {
            unreachable: vec![some_source().uuid],
            ..MigrationApi::knowing(&[(&other_source(), "myhost")])
        };
        let registry = registry_with_the_connections_of(&[
            (OTHER_SITE, &other_source()),
            (SOURCE_SITE, &some_source()),
        ]);

        let error = writable_in(&dir, UpdateState::default())
            .migrate(&registry.registry, &api)
            .unwrap_err();

        assert!(format!("{error:#}")
            .contains("could not ask server/site for the host name of its connection"));
        assert!(api.status_bodies().is_empty());
    }

    /// CMK-39502, TC-AU-052: without a connection to the server and the site
    /// of the registration, a site that knows the host gets the proof for its
    /// own site and the UUID of its connection. This covers a Python updater
    /// registered with the central site and a controller registered with a
    /// remote site.
    #[test]
    fn test_migrate_through_another_site_that_knows_the_host() {
        let dir = tempfile::TempDir::new().unwrap();
        let state_path = write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&other_source(), "myhost")]);

        let source = writable_in(&dir, UpdateState::default())
            .migrate(
                &registry_with_the_connections_of(&[("remote-server/remote", &other_source())])
                    .registry,
                &api,
            )
            .unwrap();

        let proof = LegacyRegistration::load(&state_path)
            .unwrap()
            .unwrap()
            .migration_proof(
                &crate::site_spec::SiteID::from_str("remote-server/remote").unwrap(),
                &other_source().uuid,
            );
        assert_eq!(source, Some(other_source()));
        assert_eq!(
            api.status_bodies()[0]["legacy_registration"]["proof"],
            proof
        );
    }

    fn third_source() -> UpdateSource {
        UpdateSource {
            uuid: uuid::Uuid::from_str("2da62f8f-9e4a-4b1b-8b3a-1c1a0b0f1a03").unwrap(),
            no_agent_updates: None,
        }
    }

    /// CMK-39502: the sites that know the host get the proof in turn, until one
    /// accepts it.
    #[test]
    fn test_migrate_tries_the_sites_that_know_the_host_in_turn() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api =
            MigrationApi::knowing(&[(&other_source(), "myhost"), (&third_source(), "myhost")])
                .refusing_through(&other_source(), http::StatusCode::FORBIDDEN);
        let registry = registry_with_the_connections_of(&[
            ("b-server/b", &third_source()),
            ("a-server/a", &other_source()),
        ]);

        let source = writable_in(&dir, UpdateState::default())
            .migrate(&registry.registry, &api)
            .unwrap();

        assert_eq!(source, Some(third_source()));
        assert_eq!(api.status_bodies().len(), 2);
    }

    /// CMK-39502: the error of a migration that no site accepts names every site.
    #[test]
    fn test_migrate_refused_by_every_site() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api =
            MigrationApi::knowing(&[(&other_source(), "myhost"), (&third_source(), "myhost")])
                .refusing(http::StatusCode::FORBIDDEN);
        let registry = registry_with_the_connections_of(&[
            ("a-server/a", &other_source()),
            ("b-server/b", &third_source()),
        ]);

        let error = writable_in(&dir, UpdateState::default())
            .migrate(&registry.registry, &api)
            .unwrap_err();

        let error = format!("{error:#}");
        assert!(error.contains("request to a-server/a failed"), "{error}");
        assert!(error.contains("request to b-server/b failed"), "{error}");
    }

    /// CMK-39502: the site of the registration knows the host under another
    /// name, so no connection is a candidate and nothing is sent. The error
    /// shows both names.
    #[test]
    fn test_migrate_under_another_host_name() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost.example.com")]);
        let mut updater = writable_in(&dir, UpdateState::default());

        let error = updater
            .migrate(&registry_with_one_connection().registry, &api)
            .unwrap_err();

        let error = format!("{error:#}");
        assert!(error.contains("host myhost at server/site"), "{error}");
        assert!(
            error.contains("server/site registered this host as myhost.example.com"),
            "{error}"
        );
        assert!(api.status_bodies().is_empty());
        assert_eq!(state_source(&updater), None);
    }

    #[test]
    fn test_migrate_without_a_registered_connection() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);

        let error = writable_in(&dir, UpdateState::default())
            .migrate(&TestRegistry::new().registry, &MigrationApi::default())
            .unwrap_err();

        assert!(format!("{error:#}").contains("the controller has no registered connection"));
    }

    #[test]
    fn test_migrate_names_the_site_that_did_not_answer() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi {
            unreachable: vec![some_source().uuid],
            ..Default::default()
        };

        let error = writable_in(&dir, UpdateState::default())
            .migrate(&registry_with_one_connection().registry, &api)
            .unwrap_err();

        assert!(format!("{error:#}").contains(
            "could not ask server/site for the host name of its connection: connection refused"
        ));
    }

    /// CMK-39502: a refused proof leaves the host without a source, and the
    /// next cycle tries again.
    #[test]
    fn test_migrate_refused() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let api = MigrationApi::knowing(&[(&some_source(), "myhost")])
            .refusing(http::StatusCode::FORBIDDEN);
        let registry = registry_with_one_connection();
        let mut updater = writable_in(&dir, UpdateState::default());

        let error = updater.migrate(&registry.registry, &api).unwrap_err();
        assert!(format!("{error:#}").contains("Agent update status request to server/site failed"));
        assert_eq!(state_source(&updater), None);

        assert!(updater.migrate(&registry.registry, &api).is_err());
        assert_eq!(api.status_bodies().len(), 2);
    }

    /// CMK-39502: without a source, there is no source to mark unavailable.
    #[test]
    fn test_migrate_to_a_site_without_agent_updates() {
        let dir = tempfile::TempDir::new().unwrap();
        write_python_updater_state(&dir);
        let mut updater = writable_in(&dir, UpdateState::default());

        let error = updater
            .migrate(
                &registry_with_one_connection().registry,
                &MigrationApi::knowing(&[(&some_source(), "myhost")]).without_agent_updates(),
            )
            .unwrap_err();

        assert!(format!("{error:#}").contains("serves no agent updates"));
        assert_eq!(state_source(&updater), None);
    }

    /// CMK-39502: the migration only reads the state of the Python updater.
    #[test]
    fn test_migrate_leaves_the_state_of_the_python_updater_alone() {
        let dir = tempfile::TempDir::new().unwrap();
        let state_path = write_python_updater_state(&dir);
        let before = fs::read(&state_path).unwrap();

        writable_in(&dir, UpdateState::default())
            .migrate(
                &registry_with_one_connection().registry,
                &MigrationApi::knowing(&[(&some_source(), "myhost")]),
            )
            .unwrap();

        assert_eq!(fs::read(&state_path).unwrap(), before);
    }
}
