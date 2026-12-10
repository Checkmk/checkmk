// Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
// This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
// conditions defined in the file COPYING, which is part of this source code package.

//! Which registered connection serves the agent updates of this host (TD 4.4).
//!
//! The update source follows the registered connections. Every run that
//! changes them ends with one call of [`super::after_connection_changes`],
//! which sees the registry as the run left it.

use super::backend::{Obstacle, UpdateSource};
use crate::agent_receiver_api::{AgentUpdateAuthorization, NoAgentUpdates};
use crate::config::{Registry, TrustedConnectionWithRemote, UpdaterRegistration};
use crate::modes::registration::AddedConnection;
use crate::site_spec::SiteID;
use log::Level;

/// The update source after a run that changed the registered connections.
///
/// The recorded source counts only while the registry holds its UUID: the run
/// may have deleted or replaced its connection.
///
/// # Arguments
///
/// * `recorded` - the source in the update state
/// * `added_connections` - the connections this run registered, in order
/// * `updater_registration` - the Registration option of this run
/// * `registry` - the registry as the run left it
pub fn determine_update_source(
    recorded: Option<&UpdateSource>,
    added_connections: &[AddedConnection],
    updater_registration: &UpdaterRegistration,
    registry: &Registry,
) -> Option<UpdateSource> {
    let current = recorded
        .filter(|source| {
            registry
                .retrieve_standard_connection_by_uuid(&source.uuid)
                .is_some()
        })
        .cloned();
    let mut candidates = added_connections
        .iter()
        .filter(|connection| {
            connection.agent_update_authorization == AgentUpdateAuthorization::Authorized
        })
        .map(|connection| UpdateSource {
            uuid: connection.uuid,
            no_agent_updates: None,
        });
    match updater_registration {
        UpdaterRegistration::Overwrite => candidates.next_back().or(current),
        UpdaterRegistration::Keep => current.or_else(|| candidates.next()),
        UpdaterRegistration::Manual => current,
    }
}

/// Log what a registration means for agent updates.
///
/// A refusal is a warning only where the registration could have become the
/// source.
pub fn report(
    connection: &AddedConnection,
    updater_registration: &UpdaterRegistration,
    registry: &Registry,
) {
    let Some(site_id) = registry.retrieve_standard_connection_by_uuid(&connection.uuid) else {
        return;
    };
    let authorization = connection.agent_update_authorization;
    if let Some(refusal) = refusal_message(&site_id, authorization) {
        let level = match updater_registration {
            UpdaterRegistration::Manual => Level::Info,
            UpdaterRegistration::Keep | UpdaterRegistration::Overwrite => Level::Warn,
        };
        log::log!(level, "{refusal}");
    } else if authorization == AgentUpdateAuthorization::Unavailable {
        log::info!(
            "The site {} reported no decision about agent updates for this registration. \
             Connection {} does not become the update source.",
            site_id,
            connection.uuid
        );
    }
}

/// Why a registration yields no update source, if its site reported that.
pub fn refusal_message(
    site_id: &SiteID,
    authorization: AgentUpdateAuthorization,
) -> Option<String> {
    match authorization.no_agent_updates() {
        Some(reason) => Some(no_agent_updates_message(site_id, reason)),
        None => (authorization == AgentUpdateAuthorization::NotPermitted)
            .then(|| not_permitted_message(site_id)),
    }
}

/// What a site that offers no agent updates means for this host, with the
/// remedy.
pub fn no_agent_updates_message(site_id: &SiteID, reason: NoAgentUpdates) -> String {
    match reason {
        NoAgentUpdates::CommunityEdition => format!(
            "{site_id}: Agent updates are not available on Checkmk Community edition (see \
             https://checkmk.com/pricing#feature-table for details). Please register the agent \
             controller with --automatic-updates once you upgrade to a commercial edition."
        ),
        NoAgentUpdates::NotLicensed => format!(
            "{site_id}: The license of this site does not include agent updates. Please \
             register the agent controller with --automatic-updates once it does."
        ),
    }
}

pub fn not_permitted_message(site_id: &SiteID) -> String {
    format!(
        "The registration at {site_id} permits no agent updates. The registering user needs \
         the permission \"Enable agent updates on all hosts & download all monitoring agents\" \
         (wato.download_all_agents), or \"Enable agent updates on hosts & download monitoring \
         agents\" (wato.download_agents) as a contact of this host. This connection does not \
         become the update source."
    )
}

/// A plain registration sets no update source under the Registration option
/// "manual", which is the default.
pub const REGISTER_HINT: &str =
    "Register the agent controller with --automatic-updates to set an update source.";

/// Why no site was asked, with the remedy where the controller knows one.
pub fn report_obstacle(obstacle: &Obstacle, registry: &Registry) -> String {
    match obstacle {
        Obstacle::NotOperational(_) => {
            format!("No agent update is possible for this host: {obstacle}")
        }
        Obstacle::NoSource => report_with_refusals(
            &format!("No agent update is possible for this host: {obstacle}."),
            REGISTER_HINT,
            registry,
            refusal_message,
        ),
        Obstacle::SourceNotRegistered(_) => {
            format!("No agent update is possible for this host: {obstacle}. {REGISTER_HINT}")
        }
        Obstacle::NoAgentUpdates { site_id, reason } => no_agent_updates_message(site_id, *reason),
    }
}

/// `first_line`, the refusals of the registered sites, and `hint`.
///
/// The hint helps only where a site may serve agent updates, so it is left
/// out when every registered site refused.
pub fn report_with_refusals(
    first_line: &str,
    hint: &str,
    registry: &Registry,
    refusal: impl Fn(&SiteID, AgentUpdateAuthorization) -> Option<String>,
) -> String {
    let connections = standard_connections(registry);
    let refusals: Vec<String> = connections
        .iter()
        .filter_map(|(site_id, connection)| refusal(site_id, connection.agent_update_authorization))
        .collect();
    let every_site_refused = !connections.is_empty() && refusals.len() == connections.len();

    let mut lines = vec![String::from(first_line)];
    lines.extend(refusals);
    if !every_site_refused {
        lines.push(String::from(hint));
    }
    lines.join("\n")
}

/// The connections that can reach a site. The registry holds them in hash
/// maps, so they are sorted by site for a stable output.
fn standard_connections(registry: &Registry) -> Vec<(&SiteID, &TrustedConnectionWithRemote)> {
    let mut connections: Vec<_> = registry
        .get_push_connections()
        .chain(registry.get_standard_pull_connections())
        .collect();
    connections.sort_by_key(|(site_id, _)| *site_id);
    connections
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::test_helpers::TestRegistry;
    use crate::config::ConnectionMode;
    use std::str::FromStr;

    const RECORDED: &str = "2da62f8f-9e4a-4b1b-8b3a-1c1a0b0f1a01";
    const FIRST: &str = "2da62f8f-9e4a-4b1b-8b3a-1c1a0b0f1a02";
    const SECOND: &str = "2da62f8f-9e4a-4b1b-8b3a-1c1a0b0f1a03";

    fn source(uuid: &str) -> UpdateSource {
        UpdateSource {
            uuid: uuid::Uuid::from_str(uuid).unwrap(),
            no_agent_updates: None,
        }
    }

    fn connection(uuid: &str, authorization: AgentUpdateAuthorization) -> AddedConnection {
        AddedConnection::new(uuid::Uuid::from_str(uuid).unwrap(), authorization)
    }

    fn authorized(uuid: &str) -> AddedConnection {
        connection(uuid, AgentUpdateAuthorization::Authorized)
    }

    /// A registry holding one connection per UUID, each at a site of its own.
    fn registry_holding(uuids: &[&str]) -> TestRegistry {
        uuids
            .iter()
            .enumerate()
            .fold(TestRegistry::new(), |registry, (index, uuid)| {
                registry.add_connection(
                    &ConnectionMode::Pull,
                    &format!("server/site-{index}"),
                    *uuid,
                )
            })
    }

    /// CMK-39588 AC1
    #[test]
    fn test_a_registration_without_the_permission_is_no_candidate() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[connection(FIRST, AgentUpdateAuthorization::NotPermitted)],
                &UpdaterRegistration::Overwrite,
                &registry_holding(&[RECORDED, FIRST]).registry,
            ),
            Some(source(RECORDED))
        );
    }

    /// CMK-39588 AC1, TC-AU-093
    #[test]
    fn test_a_registration_without_a_decision_is_no_candidate() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[connection(FIRST, AgentUpdateAuthorization::Unavailable)],
                &UpdaterRegistration::Overwrite,
                &registry_holding(&[RECORDED, FIRST]).registry,
            ),
            Some(source(RECORDED))
        );
    }

    /// CMK-39588 AC2, TC-AU-011
    #[test]
    fn test_keep_leaves_a_registered_source() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[authorized(FIRST)],
                &UpdaterRegistration::Keep,
                &registry_holding(&[RECORDED, FIRST]).registry,
            ),
            Some(source(RECORDED))
        );
    }

    /// CMK-39588 AC2, AC6
    #[test]
    fn test_keep_takes_the_first_registration_without_a_source() {
        assert_eq!(
            determine_update_source(
                None,
                &[authorized(FIRST), authorized(SECOND)],
                &UpdaterRegistration::Keep,
                &registry_holding(&[FIRST, SECOND]).registry,
            ),
            Some(source(FIRST))
        );
    }

    /// CMK-39588 AC2, AC6, TC-AU-011
    #[test]
    fn test_overwrite_takes_the_last_registration() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[authorized(FIRST), authorized(SECOND)],
                &UpdaterRegistration::Overwrite,
                &registry_holding(&[RECORDED, FIRST, SECOND]).registry,
            ),
            Some(source(SECOND))
        );
    }

    /// CMK-39588 AC2, TC-AU-011
    #[test]
    fn test_manual_leaves_the_source_alone() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[authorized(FIRST)],
                &UpdaterRegistration::Manual,
                &registry_holding(&[RECORDED, FIRST]).registry,
            ),
            Some(source(RECORDED))
        );
    }

    /// CMK-39588 AC3, TC-AU-011: the registration replaced the connection of the source, so
    /// the registry no longer holds the recorded UUID.
    #[test]
    fn test_keep_takes_the_registration_that_replaced_the_source() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[authorized(FIRST)],
                &UpdaterRegistration::Keep,
                &registry_holding(&[FIRST]).registry,
            ),
            Some(source(FIRST))
        );
    }

    #[test]
    fn test_a_source_whose_connection_is_gone_is_dropped() {
        assert_eq!(
            determine_update_source(
                Some(&source(RECORDED)),
                &[],
                &UpdaterRegistration::Manual,
                &registry_holding(&[]).registry,
            ),
            None
        );
    }

    /// CMK-39588 AC5, the text of the message only.
    #[test]
    fn test_the_refusal_names_the_missing_permissions() {
        let message = not_permitted_message(&SiteID::from_str("server/site").unwrap());

        assert!(message.contains("wato.download_all_agents"));
        assert!(message.contains("wato.download_agents"));
    }

    /// CMK-41723 AC4
    #[test]
    fn test_a_community_site_is_named_with_the_way_to_agent_updates() {
        let message = no_agent_updates_message(
            &SiteID::from_str("server/site").unwrap(),
            NoAgentUpdates::CommunityEdition,
        );

        assert!(message.starts_with("server/site: "));
        assert!(message.contains("Community edition"));
        assert!(message.contains("https://checkmk.com/pricing#feature-table"));
        assert!(message.contains("register the agent controller with --automatic-updates"));
    }

    /// CMK-41723 AC4
    #[test]
    fn test_a_site_without_the_license_is_named_with_the_way_to_agent_updates() {
        let message = no_agent_updates_message(
            &SiteID::from_str("server/site").unwrap(),
            NoAgentUpdates::NotLicensed,
        );

        assert!(message.starts_with("server/site: "));
        assert!(message.contains("license"));
        assert!(message.contains("register the agent controller with --automatic-updates"));
    }
}
