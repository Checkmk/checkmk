// Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

mod agent_receiver_api;
pub mod certs;
mod cli;
pub mod configuration;
mod constants;
mod environment;
#[cfg(windows)]
mod log_ext;
#[cfg(unix)]
mod log_file;
#[cfg(windows)]
pub mod mailslot_transport;
mod misc;
pub mod modes;
mod monitoring_data;
mod setup;
pub mod site_spec;
mod tls_server;
pub mod types;
pub mod updater;
mod version;
use anyhow::{bail, Context, Result as AnyhowResult};
use configuration::config;
use configuration::config::TOMLLoaderMissingSafe;
use modes::daemon::daemon;
use modes::delete_connection::{delete, delete_all};
use modes::dump::dump;
use modes::import_connection::import;
#[cfg(unix)]
use modes::install_agent::install_agent;
use modes::pull::fn_thread;
use modes::push::handle_push_cycle as push;
use modes::registration;
use modes::renew_certificate::renew_certificate;
use modes::status::status;
use modes::update::{check, update};
pub use setup::init;

use crate::updater::Updater;
#[cfg(windows)]
pub use misc::validate_elevation;

pub fn run_requested_mode(cli: cli::Cli, paths: environment::PathResolver) -> AnyhowResult<()> {
    // Dispatched before anything is loaded, because this mode runs as root and
    // works on the agent package alone.
    #[cfg(unix)]
    if let cli::Mode::InstallAgent = cli.mode {
        return install_agent(&paths.install_result_path);
    }

    configuration::migrate::migrate_registered_connections(&paths.registry_path)?;
    agent_socket_operational(&cli.mode)?;

    let runtime_config = config::RuntimeConfig::load_missing_safe(&paths.config_path)?;
    let registry = config::Registry::from_file(&paths.registry_path).with_context(|| {
        format!(
            "Error while loading registered connections from {:?}.",
            paths.registry_path
        )
    })?;
    log::info!(
        "Loaded config from '{:?}', connection registry from '{:?}'",
        paths.config_path,
        paths.registry_path
    );
    // Loaded for every mode: the updater is an integral part of the controller,
    // not a subsystem the individual modes opt into. It may be adjusted later, but
    // the updater is _always_ present and its state is _always_ relevant.
    let updater = updater::Updater::new(&paths);
    // Kept at info although the default level is still warn: the default is to be
    // raised, and the summary is then wanted on every run.
    log::info!("Updater {}", updater.summary());
    match cli.mode {
        cli::Mode::Register(reg_opts) => {
            let updater_registration =
                runtime_config.updater_registration(reg_opts.automatic_updates);
            let config = config::RegisterExistingConfig::new(runtime_config, reg_opts)?;
            let connection = registration::register_existing(&config, &paths.registry_path)?;
            let registry = config::Registry::from_file(&paths.registry_path)?;
            updater::after_connection_changes(
                &paths,
                &[connection],
                &updater_registration,
                updater::PythonUpdater::find(&paths, &config.connection_config.client_config)
                    .as_ref(),
                &registry,
            )?;
            if let Some(report) = Updater::new(&paths).missing_source(&registry) {
                println!("{report}");
            }
            Ok(())
        }
        cli::Mode::RegisterNew(reg_new_opts) => {
            let updater_registration =
                runtime_config.updater_registration(reg_new_opts.automatic_updates);
            let config = config::RegisterNewConfig::new(
                config::RegistrationConnectionConfig::from_register_new_opts(
                    runtime_config,
                    reg_new_opts.connection_opts,
                )?,
                reg_new_opts.agent_labels_raw.into_iter().collect(),
            )?;
            let connection = registration::register_new(&config, &paths.registry_path)?;
            let registry = config::Registry::from_file(&paths.registry_path)?;
            updater::after_connection_changes(
                &paths,
                &[connection],
                &updater_registration,
                updater::PythonUpdater::find(&paths, &config.connection_config.client_config)
                    .as_ref(),
                &registry,
            )?;
            if let Some(report) = Updater::new(&paths).missing_source(&registry) {
                println!("{report}");
            }
            Ok(())
        }
        cli::Mode::ProxyRegister(reg_opts) => registration::proxy_register(
            &config::RegisterExistingConfig::new(runtime_config, reg_opts)?,
        ),
        cli::Mode::Import(import_opts) => import(
            &mut config::Registry::writable(&paths.registry_path)?,
            &import_opts,
        ),
        cli::Mode::Push(client_opts) => push(
            &registry,
            &config::ClientConfig::new(runtime_config, client_opts, None),
            &setup::agent_channel(),
        ),
        cli::Mode::Pull(pull_opts) => fn_thread(config::PullConfig::new(
            runtime_config,
            pull_opts,
            registry,
        )?),
        cli::Mode::Daemon(daemon_opts) => {
            let updater_registration = runtime_config.configured_updater_registration();
            let client_config = config::ClientConfig::new(
                runtime_config.clone(),
                daemon_opts.client_opts,
                Some(daemon_opts.reg_client_opts),
            );
            let python_updater = updater::PythonUpdater::find(&paths, &client_config);
            daemon(
                paths,
                config::PullConfig::new(runtime_config, daemon_opts.pull_opts, registry)?,
                client_config,
                updater_registration,
                python_updater,
            )
        }
        cli::Mode::Dump => dump(),
        cli::Mode::Status(status_opts) => status(
            &registry,
            &config::PullConfig::new(
                runtime_config.clone(),
                // this will vanish once the Windows agent also uses the toml config
                cli::PullOpts {
                    port: None,
                    #[cfg(windows)]
                    agent_channel: None,
                },
                registry.clone(),
            )?,
            &updater,
            config::ClientConfig::new(runtime_config, status_opts.client_opts, None),
            status_opts.json,
            !status_opts.no_query_remote,
        ),
        cli::Mode::Delete(delete_opts) => {
            delete(
                &mut config::Registry::writable(&paths.registry_path)?,
                &delete_opts.connection,
            )?;
            updater::after_connection_changes(
                &paths,
                &[],
                &runtime_config.configured_updater_registration(),
                None,
                &config::Registry::from_file(&paths.registry_path)?,
            )
        }
        cli::Mode::DeleteAll(delete_all_opts) => {
            delete_all(
                &mut config::Registry::writable(&paths.registry_path)?,
                delete_all_opts.enable_insecure_connections,
            )?;
            updater::after_connection_changes(
                &paths,
                &[],
                &runtime_config.configured_updater_registration(),
                None,
                &config::Registry::from_file(&paths.registry_path)?,
            )
        }
        cli::Mode::Update(update_opts) => {
            let client_config =
                config::ClientConfig::new(runtime_config, update_opts.client_opts, None);
            let python_updater = updater::PythonUpdater::find(&paths, &client_config);
            if update_opts.check_only {
                check(
                    &updater,
                    &registry,
                    &client_config,
                    python_updater.as_ref(),
                    paths.setup_mode,
                )
            } else {
                update(
                    &mut Updater::writable(&paths)?,
                    &registry,
                    &client_config,
                    if update_opts.skip_signatures {
                        updater::SignatureCheck::Skip
                    } else {
                        updater::SignatureCheck::Required
                    },
                    python_updater.as_ref(),
                    paths.setup_mode,
                )
            }
        }
        #[cfg(unix)]
        cli::Mode::InstallAgent => {
            unreachable!("install-agent returns before the controller's files are loaded")
        }
        cli::Mode::RenewCertificate(renew_certificate_opts) => renew_certificate(
            &paths.registry_path,
            &renew_certificate_opts.connection_opts.connection,
            config::ClientConfig::new(runtime_config, renew_certificate_opts.client_opts, None),
        ),
    }
}

/// This check is currently only useful on Unix. On Windows, the internal agent address can be passed
/// on the command line, so we cannot easily check this for any mode.
fn agent_socket_operational(mode: &cli::Mode) -> AnyhowResult<()> {
    match mode {
        cli::Mode::Register(_) | cli::Mode::RegisterNew(_) | cli::Mode::Import(_) => {
            let agent_channel = setup::agent_channel();
            if agent_channel.operational() {
                Ok(())
            } else {
                bail!(format!(
                    "Something seems wrong with the agent socket ({agent_channel}), aborting"
                ))
            }
        }
        _ => Ok(()),
    }
}
