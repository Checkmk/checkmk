#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the update is known not to handle, so the rule value check can tell new from known."""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from cmk.ccc.version import Edition
from cmk.update_config.plugins.lib.rulesets import DEPRECATED_RULESET_PATTERNS, REMOVED_RULESETS
from tests.testlib.common.version import CMKVersion

_ALL_EDITIONS: Final = frozenset(edition.long for edition in Edition)
_COMMUNITY_ONLY: Final = frozenset({Edition.COMMUNITY.long})


@dataclass(frozen=True)
class Gap:
    """A known shortcoming of the update"""

    reason: str
    ticket: str | None = None
    """The ticket that tracks it, None for a decision a werk documents (see the reason)"""
    messages: Sequence[str] = ()
    """Substrings of the update's reports the gap is about, one of which a report
    has to carry: a report of the ruleset without any is a new finding. Empty
    covers every report of the ruleset: for the tables whose report is the
    reason text (REMOVED_WITHOUT_HANDLING, REJECTED_BY_THE_BASE_RELEASE)"""
    editions: frozenset[str] = _ALL_EDITIONS
    """Long edition names of the updated sites this applies to"""
    since: str | None = None
    """The base version that first wrote the values, if earlier ones do not"""
    fixed_in: str | None = None
    """The base version that stopped writing them, if a later patch release fixed it"""

    @property
    def description(self) -> str:
        return f"{self.ticket}: {self.reason}" if self.ticket else self.reason

    def applies(self, edition: str, version: str) -> bool:
        """Whether the gap applies to the edition updated from the base version"""
        base_version = CMKVersion(version)
        return (
            edition in self.editions
            and (self.since is None or base_version >= CMKVersion(self.since))
            and (self.fixed_in is None or base_version < CMKVersion(self.fixed_in))
        )

    def covers(self, edition: str, versions: Iterable[str], report: str) -> bool:
        """Whether the gap covers this report about a value these versions wrote"""
        return all(self.applies(edition, v) for v in versions) and self.matches(report)

    def matches(self, report: str) -> bool:
        return not self.messages or any(message in report for message in self.messages)


_NEGATIVE_LEVELS: Final = (
    "2.5.0 took negative levels, the form spec now insists on 0 or more"
    " (NumberInRange): the pre-flight refuses them"
)
_MINIMUM_ZERO: Final = "message='The minimum allowed value is 0.'"
"""The common finding of the leaf variants: a legacy form without bounds became a
form spec with them. The rule is the user's; refusing it is a product decision."""

_NO_PREDICTIVE_LEVELS: Final = (
    "Consider using Levels instead of SimpleLevels.",  # the pre-flight
    "Reason: Unable to transform value",  # the validation after the transformation
)


def _negative_levels() -> Gap:
    return Gap(_NEGATIVE_LEVELS, messages=(_MINIMUM_ZERO,))


KNOWN_UPDATE_GAPS: Final[Mapping[str, Gap]] = {
    "checkgroup_parameters:domino_mailqueues": _negative_levels(),
    "checkgroup_parameters:domino_transactions": _negative_levels(),
    "static_checks:domino_transactions": _negative_levels(),
    "checkgroup_parameters:domino_users": _negative_levels(),
    "static_checks:domino_users": _negative_levels(),
    "checkgroup_parameters:mail_queue_length": _negative_levels(),
    "checkgroup_parameters:mobileiron_compliance": _negative_levels(),
    "checkgroup_parameters:pulse_secure_users": _negative_levels(),
    "static_checks:pulse_secure_users": _negative_levels(),
    "static_checks:checkpoint_packets": Gap(
        f"see checkgroup_parameters:checkpoint_packets; also {_NEGATIVE_LEVELS}",
        messages=(_MINIMUM_ZERO, *_NO_PREDICTIVE_LEVELS),
    ),
    "static_checks:ibm_svc_enclosure": Gap("see checkgroup_parameters:ibm_svc_enclosure"),
    "agent_config:mk_oracle_unified": Gap(
        "2.5.0 took any cache age, the form now insists on 30 seconds or more",
        messages=("message='The minimum allowed value is 30 seconds.'",),
    ),
    "agent_config:mk_redis": Gap(
        "2.5.0 took any instance name, the form now limits it to 63 letters, digits,"
        " underscores and hyphens",
        messages=("Use at most 63 letters, digits, underscores and hyphens",),
    ),
    "agent_config:mk_sap": Gap(
        "2.5.0 took any system number, client and trace level, the form now applies digit"
        " patterns to them",
        messages=("does not match the required format '^[",),
    ),
    "agent_config:package_name": Gap(
        "2.5.0 took an empty package name, the form now applies its pattern to it",
        messages=("A package must only consist of letters, digits, dash",),
    ),
    "discovery_parameters:inventory_processes_rules": Gap(
        "the form now checks the service name's %1 style group references against the"
        " groups of the match pattern; 2.5.0 did not, so a name holding e.g. the URL"
        " escape %20 passed",
        messages=("group(s) of the regular expression, but the process matching provides",),
    ),
    "discovery_parameters:discovery_hr_processes_rules": Gap(
        "see discovery_parameters:inventory_processes_rules",
        messages=("group(s) of the regular expression, but the process matching provides",),
    ),
    "discovery_parameters:inventory_services_rules": Gap(
        "2.5.0 took any string as service pattern, the form now validates it as a"
        " regular expression",
        messages=("Invalid regular expression",),
    ),
    "agent_config:mk_filestats": Gap(
        "the 2.5 values carry a DEFAULT section key the form does not know and the migration"
        " leaves in place; the migration refuses the 2.5 values without the then optional"
        " key deployment (left as they are, the validation fails on their tuple grouping items"
        " or the missing deployment)",
        messages=(
            "Reason: Dictionary contains invalid keys: ['DEFAULT']",
            "ValueError: Unexpected value: {",  # the pre-flight and the transformation
            "location=['deployment'], message='Required field missing'",  # the validation after
            "Reason: Invalid datatype of value: <class 'tuple'>",  # the same, on grouping items
        ),
    ),
    "agent_config:mtr": Gap(
        "2.5.0 took any destination, the form now limits it to letters, numbers, dashes,"
        " underscores, dots and colons",
        messages=("destination",),
    ),
    "agent_config:super_server": Gap(
        "'auto' migrates to a dictionary with the dropped key deployment_mode"
    ),
    "agent_config:winperf": Gap("2.5 allowed an empty section name"),
    "snmp_backend_hosts": Gap(
        "werk 20124: the inline SNMP backend left the community edition on purpose, the"
        " update reports rules that still select it",
        messages=("SNMPBackendEnum.INLINE: 'Inline'> is not longer available",),
        editions=_COMMUNITY_ONLY,
    ),
    "checkgroup_parameters:apc_symmetra": Gap(
        "2.5.0p16 added cartridge_flag_states (werk 20116), which was never forward ported,"
        " so the form rejects the key",
        messages=("Dictionary contains invalid keys: ['cartridge_flag_states']",),
        since="2.5.0p16",
    ),
    "checkgroup_parameters:checkpoint_packets": Gap(
        "2.5 offered predictive levels, the form now has SimpleLevels whose migration"
        f" refuses them; also {_NEGATIVE_LEVELS}",
        messages=(*_NO_PREDICTIVE_LEVELS, _MINIMUM_ZERO),
    ),
    "checkgroup_parameters:ibm_svc_enclosure": Gap(
        "levels_lower_online_canisters became required and the migration does not add it to a"
        " value without it"
    ),
    "checkgroup_parameters:ibm_svc_total_latency": Gap(
        "see checkgroup_parameters:checkpoint_packets", messages=_NO_PREDICTIVE_LEVELS
    ),
    "special_agents:cisco_meraki": Gap(
        "werk 19855: the form insists on sections and cache_per_resource on purpose, rules"
        " that leave them empty are to be fixed by hand",
        messages=("Specify at least one section.",),
    ),
    "checkgroup_parameters:snapvault": Gap(
        "2.5 allowed an empty policy name in policy_lag_time, the form now requires one",
        messages=("'policy_name'], message='The minimum allowed length is 1.'",),
    ),
    "static_checks:snapvault": Gap(
        "see checkgroup_parameters:snapvault",
        messages=("'policy_name'], message='The minimum allowed length is 1.'",),
    ),
    "special_agents:aws": Gap(
        "_vs_v1_ssc_password migrates the proxy password back and forth through the legacy"
        " model, and migrate_to_password hands out a fresh password id each time: every"
        " update rewrites the value",
        messages=("('cmk_postprocessed', 'explicit_password', ('",),
    ),
    "static_checks:mongodb_replica_set": Gap(
        "the migration of the legacy check (63cf64573b1) dropped the ruleset binding of"
        " mongodb_replica_set_election, a check without parameters: enforced service rules"
        " naming it are rejected, the check type is no longer offered",
        messages=("mongodb_replica_set_election is not an existing element",),
    ),
    "static_checks:mssql_counters_locks": Gap(
        "werk 19249 moved mssql_counters_transactions into its own check group without an"
        " update step: enforced service rules of this group naming that check are rejected,"
        " the check type is no longer offered here",
        messages=("mssql_counters_transactions is not an existing element",),
    ),
    "notification_parameters:mkeventd": Gap(
        "2.5 took any remote Event Console address, d8b9f224f0b limits the form to IPv4"
        " since mkevent delivers to IPv4 only; rules with an IPv6 address are refused",
        messages=("message='IPv4 address'",),
    ),
}
"""Rulesets whose previous release values the update is known to report as
invalid, each with the report it is about: a listed ruleset failing in a new
way is a finding, not covered. An entry that no longer fails is reported, so
the list cannot go stale."""

REMOVED_WITHOUT_HANDLING: Final[Mapping[str, Gap]] = {
    "active_checks:bi_aggr": Gap("removed without an entry in REMOVED_RULESETS"),
    "checkgroup_parameters:vm_counter": Gap("removed without an entry in REMOVED_RULESETS"),
    "static_checks:vm_counter": Gap("removed without an entry in REMOVED_RULESETS"),
    "non_inline_snmp_hosts": Gap("removed without an entry in REMOVED_RULESETS"),
    "notification_parameters:jira_issues": Gap(
        "the notification plug-in moved to the nonfree editions, community sites keep the"
        " rules as unknown ruleset",
        editions=_COMMUNITY_ONLY,
    ),
    "notification_parameters:jsm_operations": Gap(
        "see notification_parameters:jira_issues", editions=_COMMUNITY_ONLY
    ),
    "notification_parameters:servicenow": Gap(
        "see notification_parameters:jira_issues", editions=_COMMUNITY_ONLY
    ),
}
"""Rulesets the update leaves behind as unknown: removed or renamed without
an entry in its tables."""

REJECTED_BY_THE_BASE_RELEASE: Final[Mapping[str, Gap]] = {
    "active_checks:mail": Gap(
        "werk 20007: the form wrote ('delete', 'delete') for the cleanup option, which the"
        " release's own migration rejected; the cloud edition's form has no such option",
        editions=_ALL_EDITIONS - {Edition.CLOUD.long},
        fixed_in="2.5.0p1",
    ),
    "checkgroup_parameters:aws_dynamodb_limits": Gap(
        "the migration rejects the no_levels alternative the form offers", ticket="CMK-41236"
    ),
    "static_checks:aws_dynamodb_limits": Gap(
        "see checkgroup_parameters:aws_dynamodb_limits", ticket="CMK-41236"
    ),
}
"""Rulesets whose own definition in the base release rejects a value its
form writes, so the value cannot be injected: a bug of that release. An entry
that is not rejected any more is reported."""


@dataclass(frozen=True)
class ExpectedReport:
    """A report the update makes about a rule by design"""

    message: str
    """A substring of the report"""
    ruleset: str
    """The ruleset the update reports it for"""
    applies_to: Callable[[object], bool]
    """Whether the rule's value in the base release is one the report is about"""
    reason: str
    editions: frozenset[str] = _ALL_EDITIONS
    since: str | None = None

    def applies(self, edition: str, version: str) -> bool:
        """Whether the update makes the report for the edition updated from the base version"""
        return edition in self.editions and (
            self.since is None or CMKVersion(version) >= CMKVersion(self.since)
        )


_MTR_SERVICE_NAME_KEYS: Final = (
    "hostname",
    "type",
    "enforce_what",
    "port",
    "size",
    "address",
    "max_hops",
)


def _mtr_destinations_collide(value: object) -> bool:
    """Two mtr destinations the derived service name cannot tell apart (werk 16931)"""
    if not isinstance(value, dict) or not isinstance(entries := value.get("mtr_config"), list):
        return False
    names = [
        tuple(entry.get(key) for key in _MTR_SERVICE_NAME_KEYS)
        for entry in entries
        if isinstance(entry, dict)
    ]
    return len(names) != len(set(names))


_EC2_DEDICATED_HOST_FAMILIES: Final = frozenset(
    {
        "mac2-m1ultra",
        "mac2-m2",
        "mac2-m2pro",
        "u-12tb1",
        "u-18tb1",
        "u-24tb1",
        "u-6tb1",
        "u-9tb1",
        "u7i-12tb",
        "u7i-6tb",
        "u7i-8tb",
        "u7in-16tb",
        "u7in-24tb",
        "u7in-32tb",
    }
)


def _limits_a_dedicated_host_family(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return any(
        isinstance(entry, tuple) and entry and entry[0] in _EC2_DEDICATED_HOST_FAMILIES
        for entry in value.get("running_ondemand_instances", ())
    )


def _has_an_empty_condition(value: object) -> bool:
    """Both the 2.5 shape (a string, "~" marking a regular expression) and the
    migrated one (a dict with the pattern), since a second update sees the latter"""
    if not isinstance(value, dict):
        return False
    return value.get("states") == [] or any(
        condition in ("", "~") or (isinstance(condition, dict) and condition.get("pattern") == "")
        for key in ("descriptions", "names")
        for condition in value.get(key, ())
    )


KNOWN_UPDATE_REPORTS: Final[Sequence[ExpectedReport]] = (
    ExpectedReport(
        message="Duplicate destination",
        ruleset="agent_config:mtr",
        applies_to=_mtr_destinations_collide,
        reason="werk 16931: entries the mtr service name cannot distinguish broke the plug-in,"
        " the form rejects them on purpose",
        editions=_ALL_EDITIONS - _COMMUNITY_ONLY,
    ),
    *(
        ExpectedReport(
            message=message,
            ruleset="checkgroup_parameters:aws_ec2_limits",
            applies_to=_limits_a_dedicated_host_family,
            reason="werk 22911: the Dedicated Host families were never instance types, a limit"
            " on one never had an effect; the form rejects the entry on purpose",
        )
        for message in (
            "location=['running_ondemand_instances', ",  # pre-flight validation
            "Unable to serialize invalid value. Reason: Invalid selection",  # transformation
        )
    ),
    *(
        ExpectedReport(
            message="message='The minimum allowed length is 1.'",
            ruleset=f"discovery_parameters:discovery_systemd_units_{unit}",
            applies_to=_has_an_empty_condition,
            reason="werk 22212: an empty condition never restricted anything, Setup refuses"
            " it again and the update reports the rule on purpose",
        )
        for unit in ("services", "sockets")
    ),
)
"""Reports cmk-update-config makes by design about rules whose base release
value has a known shape. A report the update does not make any more is
reported, so the table cannot go stale."""


@dataclass(frozen=True)
class Tables:
    """The tables the check judges by, as one: the real ones, or a test's

    The last two are the update's own: the rulesets whose rules it deletes on
    purpose, so their rules have not vanished."""

    known_update_gaps: Mapping[str, Gap]
    removed_without_handling: Mapping[str, Gap]
    rejected_by_the_base_release: Mapping[str, Gap]
    known_update_reports: Sequence[ExpectedReport]
    removed_rulesets: Iterable[str]
    deprecated_ruleset_patterns: Sequence[re.Pattern[str]]


TABLES: Final = Tables(
    known_update_gaps=KNOWN_UPDATE_GAPS,
    removed_without_handling=REMOVED_WITHOUT_HANDLING,
    rejected_by_the_base_release=REJECTED_BY_THE_BASE_RELEASE,
    known_update_reports=KNOWN_UPDATE_REPORTS,
    removed_rulesets=REMOVED_RULESETS,
    deprecated_ruleset_patterns=DEPRECATED_RULESET_PATTERNS,
)
