#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

import cmk.ccc.version as cmk_version
from cmk.automations import results
from cmk.automations.internal import AutomationID, AutomationResult
from cmk.automations.results import SetAutochecksInput
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.checkengine.discovery import DiscoverySettings
from cmk.checkengine.plugins import CheckPluginName
from cmk.diagnostics.automation_types import CreateDiagnosticsDumpV2Result
from cmk.events.notification_result import NotificationContext
from cmk.gui.hooks import request_memoize
from cmk.gui.i18n import _
from cmk.gui.watolib.activate_changes import (
    sync_changes_from_active_config_before_remote_automation,
)
from cmk.gui.watolib.automations import (
    check_mk_local_automation_serialized,
    check_mk_remote_automation_serialized,
    get_local_automation_failure_message,
    MKAutomationException,
)
from cmk.gui.watolib.host_attributes import CollectedHostAttributes
from cmk.gui.watolib.hosts_and_folders import collect_all_hosts, FolderTree
from cmk.ruleset_matcher.conditions import ServiceID
from cmk.ruleset_matcher.labels import HostLabel, Labels
from cmk.ruleset_matcher.matcher import RulesetName, RuleSpec
from cmk.utils.automation_config import LocalAutomationConfig, RemoteAutomationConfig
from cmk.utils.servicename import Item, ServiceName


class AutomationResponse(NamedTuple):
    command: AutomationID
    serialized_result: str
    local: bool
    cmdline: Iterable[str]


def _hosts_collected_only_for_restart_and_reload() -> Mapping[HostName, CollectedHostAttributes]:
    # The hooks handed the hosts are only called on a restart or a reload of the core.
    raise MKGeneralException("Only the restart and the reload automation collect the hosts")


def _automation_serialized(
    command: AutomationID,
    *,
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    args: Sequence[str] | None = None,
    indata: Any = "",
    stdin_data: str | None = None,
    timeout: int | None = None,
    sync: bool = True,
    non_blocking_http: bool = False,
    force_cli_interface: bool = False,
    debug: bool,
    collect_hosts: Callable[
        [], Mapping[HostName, CollectedHostAttributes]
    ] = _hosts_collected_only_for_restart_and_reload,
) -> AutomationResponse:
    if args is None:
        args = []

    if isinstance(automation_config, LocalAutomationConfig):
        cmdline, serialized_result = check_mk_local_automation_serialized(
            command=command,
            args=args,
            indata=indata,
            stdin_data=stdin_data,
            timeout=timeout,
            force_cli_interface=force_cli_interface,
            for_cmk_version=cmk_version.__version__,
            debug=debug,
            collect_all_hosts=collect_hosts,
        )
        return AutomationResponse(
            command=command,
            serialized_result=serialized_result,
            local=True,
            cmdline=cmdline,
        )

    return AutomationResponse(
        command=command,
        serialized_result=check_mk_remote_automation_serialized(
            automation_config=automation_config,
            command=command,
            args=args,
            indata=indata,
            stdin_data=stdin_data,
            timeout=timeout,
            # Syncing starts an activation, which needs a tree; the automation
            # wrappers are handed none, so the sync builds its own.
            sync=(
                sync_changes_from_active_config_before_remote_automation
                if sync
                else lambda site_id, debug: None  # noqa: ARG005
            ),
            non_blocking_http=non_blocking_http,
            debug=debug,
        ),
        local=False,
        cmdline=[],
    )


def _automation_failure(
    response: AutomationResponse,
    exception: SyntaxError,
    debug: bool,
) -> MKAutomationException:
    if response.local:
        msg = get_local_automation_failure_message(
            command=response.command,
            cmdline=response.cmdline,
            out=response.serialized_result,
            exc=exception,
            debug=debug,
        )
        return MKAutomationException(msg)
    return MKAutomationException(
        "%s: <pre>%s</pre>"
        % (
            _("Got invalid data"),
            response.serialized_result,
        )
    )


def _deserialize[ResultType: AutomationResult](
    response: AutomationResponse,
    result_type: type[ResultType],
    *,
    debug: bool,
) -> ResultType:
    try:
        return result_type.deserialize(response.serialized_result)
    except SyntaxError as excpt:
        raise _automation_failure(
            response,
            excpt,
            debug,
        )


def local_discovery(
    mode: DiscoverySettings,
    host_names: Iterable[HostName],
    *,
    scan: bool,
    raise_errors: bool,
    timeout: int | None = None,
    non_blocking_http: bool = False,
    debug: bool,
) -> results.ServiceDiscoveryResult:
    return discovery(
        automation_config=LocalAutomationConfig(),
        mode=mode,
        host_names=host_names,
        scan=scan,
        raise_errors=raise_errors,
        timeout=timeout,
        non_blocking_http=non_blocking_http,
        debug=debug,
    )


def discovery(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    mode: DiscoverySettings,
    host_names: Iterable[HostName],
    *,
    scan: bool,
    raise_errors: bool,
    timeout: int | None = None,
    non_blocking_http: bool = False,
    debug: bool,
) -> results.ServiceDiscoveryResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("service-discovery"),
            automation_config=automation_config,
            args=[
                *(("@scan",) if scan else ()),
                *(("@raiseerrors",) if raise_errors else ()),
                mode.to_automation_arg(),
                *host_names,
            ],
            timeout=timeout,
            non_blocking_http=non_blocking_http,
            debug=debug,
        ),
        results.ServiceDiscoveryResult,
        debug=debug,
    )


def special_agent_discovery_preview(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    special_agent_preview_input: results.DiagSpecialAgentInput,
    *,
    debug: bool,
) -> results.SpecialAgentDiscoveryPreviewResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("special-agent-discovery-preview"),
            automation_config=automation_config,
            args=None,
            stdin_data=special_agent_preview_input.serialize(
                cmk_version.Version.from_str(cmk_version.__version__)
            ),
            force_cli_interface=True,
            # the special agent discovery preview can take a long time depending on the underlying
            # datasource agent which can be problematic for remote setups
            timeout=5 * 60,
            debug=debug,
        ),
        results.SpecialAgentDiscoveryPreviewResult,
        debug=debug,
    )


def local_discovery_preview(
    host_name: HostName,
    *,
    prevent_fetching: bool,
    raise_errors: bool,
    debug: bool,
) -> results.ServiceDiscoveryPreviewResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("service-discovery-preview"),
            automation_config=LocalAutomationConfig(),
            args=[
                *(("@nofetch",) if prevent_fetching else ()),
                *(("@raiseerrors",) if raise_errors else ()),
                host_name,
            ],
            debug=debug,
        ),
        results.ServiceDiscoveryPreviewResult,
        debug=debug,
    )


def autodiscovery(*, debug: bool) -> results.AutodiscoveryResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("autodiscovery"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.AutodiscoveryResult,
        debug=debug,
    )


def set_autochecks_v2(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    checks: SetAutochecksInput,
    *,
    debug: bool,
) -> results.SetAutochecksV2Result:
    return _deserialize(
        _automation_serialized(
            AutomationID("set-autochecks-v2"),
            automation_config=automation_config,
            args=None,
            stdin_data=checks.serialize(),
            debug=debug,
        ),
        results.SetAutochecksV2Result,
        debug=debug,
    )


def update_host_labels(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    host_labels: Sequence[HostLabel],
    *,
    debug: bool,
) -> results.UpdateHostLabelsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("update-host-labels"),
            automation_config=automation_config,
            args=[host_name],
            indata={label.name: label.to_dict() for label in host_labels},
            debug=debug,
        ),
        results.UpdateHostLabelsResult,
        debug=debug,
    )


def rename_hosts(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    name_pairs: Sequence[tuple[HostName, HostName]],
    *,
    debug: bool,
) -> results.RenameHostsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("rename-hosts"),
            automation_config=automation_config,
            indata=name_pairs,
            non_blocking_http=True,
            debug=debug,
        ),
        results.RenameHostsResult,
        debug=debug,
    )


def get_services_labels(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    service_names: Iterable[ServiceName],
    *,
    debug: bool,
) -> results.GetServicesLabelsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-services-labels"),
            automation_config=automation_config,
            args=[host_name, *service_names],
            debug=debug,
        ),
        results.GetServicesLabelsResult,
        debug=debug,
    )


def get_service_name(
    host_name: HostName, check_plugin_name: CheckPluginName, item: Item, *, debug: bool
) -> results.GetServiceNameResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-service-name"),
            automation_config=LocalAutomationConfig(),
            args=[host_name, str(check_plugin_name), repr(item)],
            debug=debug,
        ),
        results.GetServiceNameResult,
        debug=debug,
    )


def analyse_service(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    service_name: ServiceName,
    *,
    debug: bool,
) -> results.AnalyseServiceResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("analyse-service"),
            automation_config=automation_config,
            args=[host_name, service_name],
            debug=debug,
        ),
        results.AnalyseServiceResult,
        debug=debug,
    )


def analyse_host(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    *,
    debug: bool,
) -> results.AnalyseHostResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("analyse-host"),
            automation_config=automation_config,
            args=[host_name],
            debug=debug,
        ),
        results.AnalyseHostResult,
        debug=debug,
    )


def analyze_host_rulesets(
    host_name: HostName,
    rulesets: Mapping[RulesetName, Sequence[RuleSpec]],
    *,
    debug: bool,
) -> results.AnalyzeHostRulesetsResult:
    """Which rules of each ruleset match the host, with one automation call for all of them"""
    return _deserialize(
        _automation_serialized(
            AutomationID("analyze-host-rulesets"),
            automation_config=LocalAutomationConfig(),
            args=[host_name],
            indata=rulesets,
            debug=debug,
        ),
        results.AnalyzeHostRulesetsResult,
        debug=debug,
    )


def analyze_service_rule_matches(
    host_name: HostName,
    service_or_item: str,
    service_labels: Labels,
    rules: Sequence[Sequence[RuleSpec]],
    *,
    service_id: ServiceID | None,
    debug: bool,
) -> results.AnalyzeServiceRuleMatchesResult:
    """Ask which of these rules match a service

    Services that have an identity pass it as `service_id`, so that a rule naming
    identities is matched the way the monitoring matches it.
    """
    return _deserialize(
        _automation_serialized(
            AutomationID("analyze-service-rule-matches"),
            automation_config=LocalAutomationConfig(),
            args=[host_name, service_or_item],
            indata=(rules, service_labels, service_id),
            debug=debug,
        ),
        results.AnalyzeServiceRuleMatchesResult,
        debug=debug,
    )


def analyze_host_rule_effectiveness(
    rules: Sequence[Sequence[RuleSpec]], *, debug: bool
) -> results.AnalyzeHostRuleEffectivenessResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("analyze-host-rule-effectiveness"),
            automation_config=LocalAutomationConfig(),
            args=[],
            indata=rules,
            debug=debug,
        ),
        results.AnalyzeHostRuleEffectivenessResult,
        debug=debug,
    )


def analyze_host_rule_matching_hosts(
    rules: Sequence[RuleSpec], host_names: Sequence[HostName], *, debug: bool
) -> results.AnalyzeHostRuleMatchingHostsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("analyze-host-rule-matching-hosts"),
            automation_config=LocalAutomationConfig(),
            args=[],
            indata=(rules, host_names),
            debug=debug,
        ),
        results.AnalyzeHostRuleMatchingHostsResult,
        debug=debug,
    )


def analyze_host_rulesets_ineffective_rules(
    rulesets: Mapping[RulesetName, Sequence[RuleSpec]],
    *,
    host_names: Sequence[HostName] | None = None,
    debug: bool,
) -> results.AnalyzeHostRulesetsIneffectiveRulesResult:
    """The rules of each ruleset matching no host, with one automation call for all of them

    Only the given hosts take part in the matching, all configured hosts without them.
    """
    return _deserialize(
        _automation_serialized(
            AutomationID("analyze-host-rulesets-ineffective-rules"),
            automation_config=LocalAutomationConfig(),
            args=[],
            indata=(host_names, rulesets),
            debug=debug,
        ),
        results.AnalyzeHostRulesetsIneffectiveRulesResult,
        debug=debug,
    )


def delete_hosts(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_names: Sequence[HostName],
    debug: bool,
) -> results.DeleteHostsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("delete-hosts"),
            automation_config=automation_config,
            args=host_names,
            debug=debug,
        ),
        results.DeleteHostsResult,
        debug=debug,
    )


def restart(
    hosts_to_update: Sequence[HostName] | None,
    *,
    tree: FolderTree,
    timeout: int | None,
    debug: bool,
) -> results.RestartResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("restart"),
            automation_config=LocalAutomationConfig(),
            args=hosts_to_update,
            timeout=timeout,
            debug=debug,
            collect_hosts=lambda: collect_all_hosts(tree),
        ),
        results.RestartResult,
        debug=debug,
    )


def reload(
    hosts_to_update: Sequence[HostName] | None,
    *,
    tree: FolderTree,
    timeout: int | None,
    debug: bool,
) -> results.ReloadResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("reload"),
            automation_config=LocalAutomationConfig(),
            args=hosts_to_update,
            timeout=timeout,
            debug=debug,
            collect_hosts=lambda: collect_all_hosts(tree),
        ),
        results.ReloadResult,
        debug=debug,
    )


def get_configuration(
    config_var_names: Sequence[str],
    *,
    debug: bool,
) -> results.GetConfigurationResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-configuration"),
            automation_config=LocalAutomationConfig(),
            indata=config_var_names,
            # Don't depend on the automation helper: a fresh GUI process may need
            # this while the helper is (re)starting, e.g. during `omd reload`.
            force_cli_interface=True,
            debug=debug,
        ),
        results.GetConfigurationResult,
        debug=debug,
    )


def update_merged_password_file(*, debug: bool) -> results.UpdatePasswordsMergedFileResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("update-passwords-merged-file"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.UpdatePasswordsMergedFileResult,
        debug=debug,
    )


def get_check_information(*, debug: bool) -> results.GetCheckInformationResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-check-information"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.GetCheckInformationResult,
        debug=debug,
    )


@request_memoize()
def get_check_information_cached(*, debug: bool) -> Mapping[CheckPluginName, Mapping[str, object]]:
    raw_check_dict = get_check_information(debug=debug).plugin_infos
    return {CheckPluginName(name): info for name, info in sorted(raw_check_dict.items())}


def _get_section_information(*, debug: bool) -> results.GetSectionInformationResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-section-information"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.GetSectionInformationResult,
        debug=debug,
    )


@request_memoize()
def get_section_information_cached(*, debug: bool) -> Mapping[str, Mapping[str, str]]:
    return _get_section_information(debug=debug).section_infos


def scan_parents(
    *,
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    timeout: int,
    probes: int,
    max_ttl: int,
    ping_probes: int,
    debug: bool,
) -> results.ScanParentsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("scan-parents"),
            automation_config=automation_config,
            args=[
                str(timeout),
                str(probes),
                str(max_ttl),
                str(ping_probes),
                host_name,
            ],
            debug=debug,
        ),
        results.ScanParentsResult,
        debug=debug,
    )


def diag_special_agent(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    diag_special_agent_input: results.DiagSpecialAgentInput,
    *,
    debug: bool,
) -> results.DiagSpecialAgentResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("diag-special-agent"),
            automation_config=automation_config,
            args=None,
            stdin_data=diag_special_agent_input.serialize(
                cmk_version.Version.from_str(cmk_version.__version__)
            ),
            debug=debug,
        ),
        results.DiagSpecialAgentResult,
        debug=debug,
    )


def ping_host(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    ping_host_input: results.PingHostInput,
    *,
    debug: bool,
) -> results.PingHostResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("ping-host"),
            automation_config=automation_config,
            args=None,
            stdin_data=ping_host_input.serialize(
                cmk_version.Version.from_str(cmk_version.__version__)
            ),
            debug=debug,
        ),
        results.PingHostResult,
        debug=debug,
    )


def diag_host(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    test: str,
    debug: bool,
    *args: str,
) -> results.DiagHostResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("diag-host"),
            automation_config=automation_config,
            args=[host_name, test, *args],
            debug=debug,
        ),
        results.DiagHostResult,
        debug=debug,
    )


def diag_cmk_agent(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    diag_cmk_agent_input: results.DiagCmkAgentInput,
    *,
    debug: bool,
) -> results.DiagCmkAgentResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("diag-cmk-agent"),
            automation_config=automation_config,
            args=None,
            stdin_data=diag_cmk_agent_input.serialize(
                cmk_version.Version.from_str(cmk_version.__version__)
            ),
            debug=debug,
        ),
        results.DiagCmkAgentResult,
        debug=debug,
    )


def diag_snmp(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    diag_snmp_input: results.DiagSnmpInput,
    *,
    debug: bool,
) -> results.DiagSnmpResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("diag-snmp"),
            automation_config=automation_config,
            args=None,
            stdin_data=diag_snmp_input.serialize(
                cmk_version.Version.from_str(cmk_version.__version__)
            ),
            debug=debug,
        ),
        results.DiagSnmpResult,
        debug=debug,
    )


def active_check(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    check_type: str,
    item: str,
    *,
    debug: bool,
) -> results.ActiveCheckResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("active-check"),
            automation_config=automation_config,
            args=[host_name, check_type, item],
            sync=False,
            debug=debug,
        ),
        results.ActiveCheckResult,
        debug=debug,
    )


def update_dns_cache(
    *,
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    debug: bool,
) -> results.UpdateDNSCacheResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("update-dns-cache"),
            automation_config=automation_config,
            debug=debug,
        ),
        results.UpdateDNSCacheResult,
        debug=debug,
    )


def get_agent_output(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    host_name: HostName,
    agent_type: str,
    timeout: int | None,
    *,
    cached: bool,
    debug: bool,
) -> results.GetAgentOutputResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("get-agent-output"),
            automation_config=automation_config,
            # Keep the directive trailing: older versions ignore extra arguments.
            args=[host_name, agent_type, *(("@cached",) if cached else ())],
            timeout=timeout,
            debug=debug,
        ),
        results.GetAgentOutputResult,
        debug=debug,
    )


def notification_replay(
    notification_number: int, *, debug: bool
) -> results.NotificationReplayResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("notification-replay"),
            automation_config=LocalAutomationConfig(),
            args=[str(notification_number)],
            debug=debug,
        ),
        results.NotificationReplayResult,
        debug=debug,
    )


def notification_analyse(
    notification_number: int, *, debug: bool
) -> results.NotificationAnalyseResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("notification-analyse"),
            automation_config=LocalAutomationConfig(),
            args=[str(notification_number)],
            debug=debug,
        ),
        results.NotificationAnalyseResult,
        debug=debug,
    )


def notification_test(
    raw_context: NotificationContext,
    dispatch: str,
    *,
    debug: bool,
) -> results.NotificationTestResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("notification-test"),
            automation_config=LocalAutomationConfig(),
            args=[json.dumps(raw_context), dispatch],
            debug=debug,
        ),
        results.NotificationTestResult,
        debug=debug,
    )


def notification_get_bulks(*, only_ripe: bool, debug: bool) -> results.NotificationGetBulksResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("notification-get-bulks"),
            automation_config=LocalAutomationConfig(),
            args=[str(int(only_ripe))],
            debug=debug,
        ),
        results.NotificationGetBulksResult,
        debug=debug,
    )


def create_diagnostics_dump_v2(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    serialized_selection: str,
    timeout: int,
    *,
    debug: bool,
) -> CreateDiagnosticsDumpV2Result:
    return _deserialize(
        _automation_serialized(
            AutomationID("create-diagnostics-dump-v2"),
            automation_config=automation_config,
            args=[serialized_selection],
            timeout=timeout,
            non_blocking_http=True,
            debug=debug,
        ),
        CreateDiagnosticsDumpV2Result,
        debug=debug,
    )


def bake_agents(
    *,
    indata: Mapping[str, Any] | None,
    force_automation_cli_interface: bool,
    debug: bool,
) -> results.BakeAgentsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("bake-agents"),
            automation_config=LocalAutomationConfig(),
            indata="" if indata is None else indata,
            force_cli_interface=force_automation_cli_interface,
            debug=debug,
        ),
        results.BakeAgentsResult,
        debug=debug,
    )


def bakery_changed_targets(*, debug: bool) -> results.BakeryChangedTargetsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("bakery-changed-targets"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.BakeryChangedTargetsResult,
        debug=debug,
    )


def find_unknown_check_parameter_rule_sets(
    *, debug: bool
) -> results.UnknownCheckParameterRuleSetsResult:
    return _deserialize(
        _automation_serialized(
            AutomationID("find-unknown-check-parameter-rule-sets"),
            automation_config=LocalAutomationConfig(),
            debug=debug,
        ),
        results.UnknownCheckParameterRuleSetsResult,
        debug=debug,
    )
