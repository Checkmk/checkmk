#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

"""Concrete implementation of checkers functionality."""

import functools
import logging
import socket
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, override

import cmk.ccc.resulttype as result
import cmk.checkengine.plugin_backend as agent_based_register
import cmk.livestatus_client as livestatus
import cmk.utils.paths
from cmk.agent_based.prediction_backend import (
    InjectedParameters,
    lookup_predictive_levels,
    PredictionParameters,
)
from cmk.agent_based.v1 import IgnoreResults, IgnoreResultsError, Metric, State
from cmk.agent_based.v1 import Result as CheckFunctionResult
from cmk.agent_based.v3_unstable import Metric as MetricV3Unstable
from cmk.agent_based.v3_unstable import ParseFailure
from cmk.base.config import ConfigCache
from cmk.base.errorhandling import create_check_crash_dump
from cmk.ccc.cpu_tracking import CPUTracker
from cmk.ccc.exceptions import MKTimeout
from cmk.ccc.hostaddress import Cluster, HostAddress, HostName, MonitoredHost, RealHost
from cmk.checkengine.checkerplugin import (
    AggregatedResult,
    CheckerPlugin,
    ConfiguredService,
)
from cmk.checkengine.checking import cluster_mode
from cmk.checkengine.discovery import (
    ABCDiscoveryConfig,
    get_plugin_parameters,
    HostLabelPlugin,
)
from cmk.checkengine.fetcher_abc import Fetcher, FetcherFunction, FetchResult, Mode
from cmk.checkengine.fetcher_utils.secrets import AdHocSecrets, FetcherSecrets, StoredSecrets
from cmk.checkengine.fetcher_utils.trigger import FetcherTrigger
from cmk.checkengine.fetchers.program import ProgramFetcher
from cmk.checkengine.fetchers.tcp import TLSConfig
from cmk.checkengine.filecache import FileCache, FileCacheOptions, MaxAge, NoCache
from cmk.checkengine.helper_interface import (
    AgentRawData,
    FetcherType,
    HostKey,
    SourceInfo,
    SourceType,
)
from cmk.checkengine.parser import (
    HostSections,
    make_parser,
    parse_raw_data,
    ParserConfig,
    SectionNameCollection,
    SectionStore,
)
from cmk.checkengine.plugins import (
    AgentBasedPlugins,
    AutocheckEntry,
    CheckPluginName,
    DiscoveryPlugin,
    FinalCheckFunction,
    FinalCheckResult,
    ParsedSectionName,
    ReportedParseFailure,
    SectionName,
)
from cmk.checkengine.plugins import AgentSectionPlugin as AgentSectionPluginAPI
from cmk.checkengine.plugins import CheckPlugin as CheckPluginAPI
from cmk.checkengine.plugins import SNMPSectionPlugin as SNMPSectionPluginAPI
from cmk.checkengine.sectionparser import (
    Provider,
    ResolvedResult,
    SectionPlugin,
)
from cmk.checkengine.sectionparserutils import (
    get_cache_info,
    get_section_cluster_kwargs,
    get_section_kwargs,
)
from cmk.checkengine.snmplib import SNMPBackendEnum
from cmk.checkengine.source_abc import (
    Source,
    SourceConfig,
)
from cmk.checkengine.source_builder import SourceBuilder
from cmk.checkengine.specs.checkresults import (
    ActiveCheckResult,
    MetricTuple,
    ServiceCheckResult,
    ServiceState,
    state_markers,
    SubmittableServiceCheckResult,
    UnsubmittableServiceCheckResult,
)
from cmk.checkengine.specs.parameters import Parameters
from cmk.checkengine.summarize import summarize, SummaryConfig
from cmk.checkengine.value_store import ValueStoreManager
from cmk.ruleset_matcher.ruleset_name import RuleSetName
from cmk.ruleset_matcher.tags import HostTags
from cmk.server_side_calls_backend import ExecutableFinder, SpecialAgentCommandLine
from cmk.utils.ip_lookup import (
    IPLookup,
    IPLookupOptional,
    IPStackConfig,
)
from cmk.utils.prediction import make_updated_predictions, MetricRecord, PredictionStore
from cmk.utils.prediction import Paths as PredictionPaths
from cmk.utils.servicename import ServiceName

__all__ = [
    "CheckerPluginMapper",
    "CMKFetcher",
    "CMKParser",
    "CMKSummarizer",
    "DiscoveryPluginMapper",
    "get_aggregated_result",
    "HostLabelPluginMapper",
    "SectionPluginMapper",
    "SpecialAgentFetcher",
]

type _Labels = Mapping[str, str]
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckerConfig:
    only_from: Callable[[HostName], None | str | list[str]]
    effective_service_level: Callable[[HostName, ServiceName, _Labels], int]
    get_clustered_service_configuration: Callable[
        [HostName, ServiceName, _Labels],
        tuple[cluster_mode.ClusterMode, Mapping[str, object]],
    ]
    effective_host: Callable[[HostName, ServiceName, _Labels], HostName]
    get_snmp_backend: Callable[[HostName], SNMPBackendEnum]
    timeperiods_active: Mapping[str, bool]


def _fetch_all(
    trigger: FetcherTrigger,
    sources: Iterable[Source],
    file_cache_options: FileCacheOptions,
    mode: Mode,
    secrets: FetcherSecrets,
    *,
    simulation: bool,
    debug: bool,
) -> Sequence[FetchResult]:
    return [
        _do_fetch(
            trigger,
            source.source_info(),
            source.file_cache(simulation=simulation, file_cache_options=file_cache_options),
            source.fetcher(),
            mode,
            secrets,
            debug=debug,
        )
        for source in sources
    ]


def _do_fetch(  # type: ignore[explicit-any]
    trigger: FetcherTrigger,
    source_info: SourceInfo,
    file_cache: FileCache,
    fetcher: Fetcher,
    mode: Mode,
    secrets: FetcherSecrets,
    *,
    debug: bool,
) -> FetchResult:
    logger.debug("Fetching source: %(source_info)s", {"source_info": source_info})
    with CPUTracker(logger.debug) as tracker:
        raw_data, cached_at = trigger.get_raw_data(file_cache, fetcher, mode, secrets, debug=debug)
    return FetchResult(source_info, raw_data, tracker.duration, cached_at)


class CMKParser:
    def __init__(
        self,
        config: ParserConfig,
        *,
        selected_sections: SectionNameCollection,
        keep_outdated: bool,
        debug: bool,
    ) -> None:
        self.config: Final = config
        self.selected_sections: Final = selected_sections
        self.keep_outdated: Final = keep_outdated
        self.debug: Final = debug

    def __call__(
        self,
        fetched: Iterable[FetchResult],
    ) -> Sequence[tuple[SourceInfo, result.Result[HostSections, Exception]]]:
        """Parse fetched data."""
        logger.debug("Parse fetcher results")
        output: list[tuple[SourceInfo, result.Result[HostSections, Exception]]] = []
        section_cache_path = cmk.utils.paths.var_dir
        # Special agents can produce data for the same check_plugin_name on the same host, in this case
        # the section lines need to be extended
        for fetch_result in fetched:
            source = fetch_result.source
            source_result = parse_raw_data(
                make_parser(
                    self.config,
                    source.hostname,
                    source.ipaddress,
                    source.fetcher_type,
                    cached_at=fetch_result.cached_at,
                    omd_root=cmk.utils.paths.omd_root,
                    persisted_section_dir=SectionStore.make_persisted_section_dir(
                        source.hostname,
                        ident=source.ident,
                        section_cache_path=section_cache_path,
                    ),
                    keep_outdated=self.keep_outdated,
                    debug=self.debug,
                ),
                fetch_result.raw_data,
                selection=self.selected_sections,
            )
            output.append((source, source_result))
        return output


class CMKSummarizer:
    def __init__(
        self,
        host_name: HostName,
        summary_config: Callable[[HostName, str], SummaryConfig],
        *,
        override_non_ok_state: ServiceState | None = None,
    ) -> None:
        self.host_name: Final = host_name
        self.summary_config: Final = summary_config
        self.override_non_ok_state: Final = override_non_ok_state

    def __call__(
        self,
        host_sections: Iterable[tuple[SourceInfo, result.Result[HostSections, Exception]]],
    ) -> Iterable[ActiveCheckResult]:
        return (
            results
            if (
                results := [
                    _summarize_host_sections(
                        host_sections,
                        source,
                        self.summary_config(source.hostname, source.ident),
                        override_non_ok_state=self.override_non_ok_state,
                        node_name=(source.hostname if source.hostname != self.host_name else None),
                    )
                    for source, host_sections in host_sections
                ]
            )
            else [ActiveCheckResult(state=3, summary="No data source configured")]
        )


def _summarize_host_sections(
    host_sections: result.Result[HostSections, Exception],
    source: SourceInfo,
    config: SummaryConfig,
    *,
    override_non_ok_state: ServiceState | None = None,
    node_name: HostName | None = None,
) -> ActiveCheckResult:
    node_suffix = f" on node {node_name}" if node_name is not None else ""
    return ActiveCheckResult.from_subresults(
        *(
            ActiveCheckResult(
                state=(
                    s.state
                    if (s.state == 0 or override_non_ok_state is None)
                    else override_non_ok_state
                ),
                summary=f"[{source.ident}] {s.summary}{node_suffix}" if idx == 0 else s.summary,
                details=s.details,
                metrics=s.metrics,
            )
            for idx, s in enumerate(
                summarize(
                    host_sections,
                    config,
                    fetcher_type=source.fetcher_type,
                )
            )
        )
    )


class SpecialAgentFetcher(FetcherFunction):
    def __init__(
        self,
        trigger: FetcherTrigger,
        secrets: FetcherSecrets,
        *,
        agent_name: str,
        cmds: Iterator[SpecialAgentCommandLine],
        is_cmc: bool,
        debug: bool,
    ) -> None:
        self.trigger: Final = trigger
        self.debug: Final = debug
        self.agent_name: Final = agent_name
        self.cmds: Final = cmds
        self.secrets: Final = secrets
        self.is_cmc: Final = is_cmc

    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        source_info = SourceInfo(
            hostname=host.name,
            ipaddress=ip_address,
            ident=f"special_{self.agent_name}",
            fetcher_type=FetcherType.SPECIAL_AGENT,
            source_type=SourceType.HOST,
        )
        return [
            _do_fetch(
                self.trigger,
                source_info,
                NoCache(),
                ProgramFetcher(cmdline=cmd.cmdline, stdin=cmd.stdin, is_cmc=self.is_cmc),
                Mode.DISCOVERY,
                self.secrets,
                debug=self.debug,
            )
            for cmd in self.cmds
        ]


@dataclass(frozen=True, kw_only=True)
class _FetchTarget:
    host_name: HostName
    ip_family: Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]
    ip_stack_config: IPStackConfig
    ip_address: HostAddress | None
    force_snmp_cache_refresh: bool


class CMKFetcher(FetcherFunction):
    def __init__(
        self,
        config_cache: ConfigCache,
        host_tags: HostTags,
        get_relay_id: Callable[[HostName], str | None],
        make_trigger: Callable[[str | None], FetcherTrigger],
        source_config: SourceConfig,
        plugins: AgentBasedPlugins,
        *,
        # alphabetically sorted
        default_address_family: Callable[
            [HostName], Literal[socket.AddressFamily.AF_INET, socket.AddressFamily.AF_INET6]
        ],
        file_cache_options: FileCacheOptions,
        force_snmp_cache_refresh: bool,
        get_ip_stack_config: Callable[[HostName], IPStackConfig],
        ip_address_of: IPLookup,
        # Strict lookup for the host's own address, raising if it fails.  Discovery
        # deliberately omits it: a failed lookup must not abort the discovery of the
        # sources that need no address at all.  The inventory of marked hosts omits it,
        # too, so that one host cannot end the run.  Checking and the other inventories
        # pass it.
        ip_address_of_mandatory: IPLookup | None = None,
        ip_address_of_mgmt: IPLookupOptional,
        mode: Mode,
        secrets_config_relay: AdHocSecrets | StoredSecrets,
        secrets_config_site: StoredSecrets,
        simulation_mode: bool,
        max_cachefile_age: MaxAge | None = None,
        debug: bool,
    ) -> None:
        self.config_cache: Final = config_cache
        self.debug: Final = debug
        self.host_tags: Final = host_tags
        self.get_relay_id: Final = get_relay_id
        self.make_trigger: Final = make_trigger
        self.default_address_family: Final = default_address_family
        self.source_config: Final = source_config
        self.plugins: Final = plugins
        self.file_cache_options: Final = file_cache_options
        self.force_snmp_cache_refresh: Final = force_snmp_cache_refresh
        self.get_ip_stack_config: Final = get_ip_stack_config
        self.ip_address_of: Final = ip_address_of
        self.ip_address_of_mandatory: Final = ip_address_of_mandatory
        self.ip_address_of_mgmt: Final = ip_address_of_mgmt
        self.mode: Final = mode
        self.secrets_config_relay: Final = secrets_config_relay
        self.secrets_config_site: Final = secrets_config_site
        self.simulation_mode: Final = simulation_mode
        self.max_cachefile_age: Final = max_cachefile_age

    def _lookup_ip_address(
        self, host_name: HostName, ip_stack_config: IPStackConfig
    ) -> HostAddress | None:
        """Look up the host address.

        The answer may be the unspecified address (``0.0.0.0`` / ``::``): a
        tolerant `ConfiguredIPLookup` substitutes it for one it failed to
        obtain, and it can just as well be configured or faked explicitly.
        Either way it is passed on unchanged -- the consumers of the result
        recognise it as "no address" and refuse to contact it.
        """
        if ip_stack_config is IPStackConfig.NO_IP:
            return None
        if self.ip_address_of_mandatory is not None:
            return self.ip_address_of_mandatory(host_name, self.default_address_family(host_name))
        return self.ip_address_of(host_name, self.default_address_family(host_name))

    def _fetch_target(
        self,
        host_name: HostName,
        ip_address: HostAddress | None,
        *,
        force_snmp_cache_refresh: bool,
    ) -> _FetchTarget:
        ip_stack_config = self.get_ip_stack_config(host_name)
        return _FetchTarget(
            host_name=host_name,
            ip_family=self.default_address_family(host_name),
            ip_stack_config=ip_stack_config,
            ip_address=ip_address or self._lookup_ip_address(host_name, ip_stack_config),
            force_snmp_cache_refresh=force_snmp_cache_refresh,
        )

    def _fetch_targets(
        self, host: MonitoredHost, ip_address: HostAddress | None
    ) -> Sequence[_FetchTarget]:
        match host:
            case RealHost(name=host_name):
                return [
                    self._fetch_target(
                        host_name,
                        ip_address,
                        force_snmp_cache_refresh=self.force_snmp_cache_refresh,
                    )
                ]
            case Cluster(nodes=nodes):
                return [
                    self._fetch_target(node, None, force_snmp_cache_refresh=False) for node in nodes
                ]

    @override
    def __call__(
        self, host: MonitoredHost, *, ip_address: HostAddress | None
    ) -> Sequence[FetchResult]:
        host_name = host.name
        # we might be checking a cluster, but the relay id is always the same.
        relay_id = self.get_relay_id(host_name)

        tls_config = TLSConfig(
            cas_dir=Path(cmk.utils.paths.agent_cas_dir),
            ca_store=Path(cmk.utils.paths.agent_cert_store),
            site_crt=Path(cmk.utils.paths.site_cert_file),
        )
        secrets_config = self.secrets_config_relay if relay_id else self.secrets_config_site
        logger.debug("Fetching data")
        return [
            *_fetch_all(
                self.make_trigger(relay_id),
                SourceBuilder(
                    self.plugins,
                    target.host_name,
                    target.ip_family,
                    target.ip_address,
                    target.ip_stack_config,
                    source_config=self.source_config,
                    force_snmp_cache_refresh=target.force_snmp_cache_refresh,
                    simulation_mode=self.simulation_mode,
                    file_cache_options=self.file_cache_options,
                    file_cache_max_age=(
                        self.max_cachefile_age or self.config_cache.max_cachefile_age(host_name)
                    ),
                    snmp_backend=self.config_cache.get_snmp_backend(target.host_name),
                    file_cache_path_base=cmk.utils.paths.omd_root,
                    file_cache_path_relative=cmk.utils.paths.relative_data_source_cache_dir,
                    tcp_cache_path_relative=cmk.utils.paths.relative_tcp_cache_dir,
                    tls_config=tls_config,
                    computed_datasources=self.config_cache.computed_datasources(target.host_name),
                    datasource_programs=self.config_cache.datasource_programs(target.host_name),
                    tag_list=self.host_tags.tag_list(target.host_name),
                    management_ip=self.ip_address_of_mgmt(target.host_name, target.ip_family),
                    management_protocol=self.config_cache.management_protocol(target.host_name),
                    special_agent_command_lines=self.config_cache.special_agent_command_lines(
                        target.host_name,
                        target.ip_family,
                        target.ip_address,
                        secrets_config=secrets_config,
                        ip_address_of=self.ip_address_of,
                        executable_finder=ExecutableFinder(
                            # NOTE: we can't ignore these, they're an API promise.
                            cmk.utils.paths.local_special_agents_dir,
                            cmk.utils.paths.special_agents_dir,
                            prefix_map=(
                                () if relay_id is None else ((cmk.utils.paths.omd_root, Path()),)
                            ),
                        ),
                        for_relay=relay_id is not None,
                    ),
                    is_pull_host=self.config_cache.is_pull_host(target.host_name),
                    check_mk_check_interval=self.config_cache.check_mk_check_interval(
                        target.host_name
                    ),
                    metrics_association=self.config_cache.metrics_association(target.host_name),
                    omd_root=cmk.utils.paths.omd_root,
                ).sources,
                file_cache_options=self.file_cache_options,
                mode=self.mode,
                secrets=secrets_config,
                simulation=self.simulation_mode,
                debug=self.debug,
            )
            for target in self._fetch_targets(host, ip_address)
        ]


class SectionPluginMapper(Mapping[SectionName, SectionPlugin]):
    def __init__(
        self,
        sections: Mapping[SectionName, AgentSectionPluginAPI | SNMPSectionPluginAPI],
    ) -> None:
        self._sections = sections

    @override
    def __getitem__(self, __key: SectionName) -> SectionPlugin:
        plugin = self._sections.get(__key)
        return (
            SectionPlugin.trivial(__key)
            if plugin is None
            else SectionPlugin(
                supersedes=plugin.supersedes,
                parse_function=plugin.parse_function,
                parsed_section_name=plugin.parsed_section_name,
            )
        )

    @override
    def __iter__(self) -> Iterator[SectionName]:
        return iter(self._sections)

    @override
    def __len__(self) -> int:
        return len(self._sections)


def _make_parameters_getter(
    discovery_config: ABCDiscoveryConfig,
    plugin: AgentSectionPluginAPI | SNMPSectionPluginAPI,
) -> Callable[[HostName], Sequence[Parameters] | Parameters | None]:
    """wrapper for partial, which is not supported by mypy"""

    def get_parameters(host_name: HostName) -> Sequence[Parameters] | Parameters | None:
        return get_plugin_parameters(
            host_name,
            discovery_config,
            default_parameters=plugin.host_label_default_parameters,
            ruleset_name=plugin.host_label_ruleset_name,
            ruleset_type=plugin.host_label_ruleset_type,
        )

    return get_parameters


class HostLabelPluginMapper(Mapping[SectionName, HostLabelPlugin]):
    def __init__(
        self,
        *,
        discovery_config: ABCDiscoveryConfig,
        sections: Mapping[SectionName, AgentSectionPluginAPI | SNMPSectionPluginAPI],
    ) -> None:
        super().__init__()
        self._discovery_config: Final = discovery_config
        self._sections = sections

    @override
    def __getitem__(self, __key: SectionName) -> HostLabelPlugin:
        plugin = self._sections.get(__key)
        return (
            HostLabelPlugin(
                function=plugin.host_label_function,
                parameters=_make_parameters_getter(self._discovery_config, plugin),
            )
            if plugin is not None
            else HostLabelPlugin.trivial()
        )

    @override
    def __iter__(self) -> Iterator[SectionName]:
        return iter(self._sections)

    @override
    def __len__(self) -> int:
        return len(self._sections)


class CheckerPluginMapper(Mapping[CheckPluginName, CheckerPlugin]):
    # See comment to SectionPluginMapper.
    def __init__(
        self,
        config: CheckerConfig,
        check_plugins: Mapping[CheckPluginName, CheckPluginAPI],
        value_store_manager: ValueStoreManager,
        *,
        get_agent_output: Callable[[], AgentRawData | None],
        omd_root: Path,
        debug: bool,
    ):
        self.config: Final = config
        self.value_store_manager: Final = value_store_manager
        self.get_agent_output: Final = get_agent_output
        self.check_plugins: Final = check_plugins
        self.omd_root: Final = omd_root
        self.debug: Final = debug

    @override
    def __getitem__(self, __key: CheckPluginName) -> CheckerPlugin:
        plugin = agent_based_register.get_check_plugin(__key, self.check_plugins)
        if plugin is None:
            raise KeyError(__key)

        def check_function(
            host: MonitoredHost,
            service: ConfiguredService,
            *,
            providers: Mapping[HostKey, Provider],
            is_preview: bool,
        ) -> AggregatedResult:
            host_name = host.name
            check_function = _get_check_function(
                plugin,
                lambda: self.config.get_clustered_service_configuration(
                    host_name, service.description, service.labels
                ),
                host,
                service,
                self.value_store_manager,
            )
            return get_aggregated_result(
                host,
                providers=providers,
                service=service,
                plugin=plugin,
                check_function=check_function,
                get_agent_output=self.get_agent_output,
                get_effective_host=self.config.effective_host,
                snmp_backend=self.config.get_snmp_backend(host_name),
                get_parameters=lambda: _compute_final_check_parameters(
                    host_name, service, self.config, is_preview, self.omd_root, debug=self.debug
                ),
                debug=self.debug,
            )

        return CheckerPlugin(
            sections=plugin.sections,
            function=check_function,
            default_parameters=plugin.check_default_parameters,
            ruleset_name=plugin.check_ruleset_name,
            discovery_ruleset_name=plugin.discovery_ruleset_name,
        )

    @override
    def __iter__(self) -> Iterator[CheckPluginName]:
        return iter(self.check_plugins)

    @override
    def __len__(self) -> int:
        return len(self.check_plugins)


def _make_rrd_data_getter(
    host_name: HostAddress, service_name: ServiceName, *, debug: bool
) -> Callable[[str, int, int], MetricRecord | None]:
    """Replacement for `partial` which is not supported by mypy"""

    def get_rrd_data(rpn: str, fromtime: int, untiltime: int) -> MetricRecord | None:
        try:
            return livestatus.get_rrd_data(
                livestatus.LocalConnection(), host_name, service_name, rpn, fromtime, untiltime
            )
        except (
            ()
            if debug
            else (
                livestatus.MKLivestatusSocketError,
                livestatus.MKLivestatusNotFoundError,
                livestatus.LqUnsafeValueError,
            )
        ) as e:
            logger.warning("Cannot get historic metrics via Livestatus: %(error)s", {"error": e})
        return None

    return get_rrd_data


_PLUGINS_WITH_PREDICTIVE_OTEL_METRICS_HACK: Final = (
    CheckPluginName("otel_metrics"),
    CheckPluginName("otel_azure_metrics"),
)


def update_predictive_levels(
    metric_name: str, levels: tuple, direction: Literal["upper", "lower"]
) -> tuple:
    match levels:
        case ("cmk_postprocessed", "predictive_levels", dict() as lvl):
            return (
                "cmk_postprocessed",
                "predictive_levels",
                {
                    **lvl,
                    "__reference_metric__": metric_name,
                    "__direction__": direction,
                },
            )
        case _:
            return levels


def _special_processing_hack_for_predictive_otel_metrics(
    params: Mapping[str, object],
) -> Mapping[str, object]:
    match params:
        case {"metrics": ("multi_metrics", list() as metrics)}:
            for metric in metrics:
                metric["levels_lower"] = update_predictive_levels(
                    metric["metric_name"],
                    metric.get("levels_lower", ("no_levels", None)),
                    "lower",
                )
                metric["levels_upper"] = update_predictive_levels(
                    metric["metric_name"],
                    metric.get("levels_upper", ("no_levels", None)),
                    "upper",
                )
            return {"metrics": ("multi_metrics", metrics)}
        case _:
            return params


def _compute_final_check_parameters(
    host_name: HostName,
    service: ConfiguredService,
    checker_config: CheckerConfig,
    is_preview: bool,
    omd_root: Path,
    debug: bool,
) -> Parameters:
    params = service.parameters.evaluate(checker_config.timeperiods_active.get, debug=debug)

    if not _needs_postprocessing(params):
        return Parameters(params)

    # We have this special case for the otel and otel_azure plug-ins, where we want to have
    # predictive levels, but don't know the metric names ahead of time.
    if service.check_plugin_name in _PLUGINS_WITH_PREDICTIVE_OTEL_METRICS_HACK:
        params = _special_processing_hack_for_predictive_otel_metrics(params)

    # Most of the following are only needed for individual plugins, actually.
    # We delay every computation until needed.

    def make_prediction() -> InjectedParameters:
        prediction_store = PredictionStore(
            PredictionPaths(omd_root).service_dir(host_name, service.description)
        )
        # In the past the creation of predictions (and the livestatus query needed)
        # was performed inside the check plug-ins context.
        # We should consider moving this side effect even further up the stack
        return InjectedParameters(
            meta_file_path_template=prediction_store.meta_file_path_template,
            predictions=make_updated_predictions(
                prediction_store,
                _make_rrd_data_getter(host_name, service.description, debug=debug),
                time.time(),
            ),
        )

    config = PostprocessingServiceConfig(
        only_from=lambda: checker_config.only_from(host_name),
        prediction=make_prediction,
        service_level=lambda: checker_config.effective_service_level(
            host_name, service.description, service.labels
        ),
        host_name=str(host_name),
        service_name=str(service.description),
        is_preview=is_preview,
    )
    return Parameters({k: postprocess_configuration(v, config) for k, v in params.items()})


def _plugin_check_function(
    plugin: CheckPluginAPI,
    get_clustered_service_configuration: Callable[
        [], tuple[cluster_mode.ClusterMode, Mapping[str, object]]
    ],
    host: MonitoredHost,
    service: ConfiguredService,
    value_store_manager: ValueStoreManager,
) -> FinalCheckFunction:
    match host:
        case Cluster():
            return cluster_mode.get_cluster_check_function(
                *get_clustered_service_configuration(),
                plugin=plugin,
                service_id=service.id(),
                value_store_manager=value_store_manager,
            )
        case RealHost():
            return plugin.check_function


def _get_check_function(  # type: ignore[explicit-any]
    plugin: CheckPluginAPI,
    get_clustered_service_configuration: Callable[
        [], tuple[cluster_mode.ClusterMode, Mapping[str, object]]
    ],
    host: MonitoredHost,
    service: ConfiguredService,
    value_store_manager: ValueStoreManager,
) -> Callable[..., _Subresults]:
    assert plugin.name == service.check_plugin_name
    check_function = _plugin_check_function(
        plugin, get_clustered_service_configuration, host, service, value_store_manager
    )

    @functools.wraps(check_function)
    def __check_function(*args: object, **kw: object) -> _Subresults:
        with value_store_manager.namespace(service.id()):
            return _consume_check_results(check_function(*args, **kw))

    return __check_function


@dataclass(frozen=True)
class _Subresults:
    ignore_results: Sequence[IgnoreResults]
    metrics: Sequence[MetricTuple]
    results: Sequence[CheckFunctionResult]
    parse_failures: Sequence[ParseFailure]


def _aggregate_results(
    subresults: _Subresults, crash_reports: Sequence[CheckFunctionResult]
) -> ServiceCheckResult:
    # Impedance matching part of `get_check_function()`.
    ignore_results = subresults.ignore_results
    metrics = subresults.metrics
    results = [*subresults.results, *crash_reports]

    if not ignore_results and not results:  # Check returned nothing
        return SubmittableServiceCheckResult.item_not_found()

    state = int(State.worst(*(r.state for r in results))) if results else 0
    output = _aggregate_texts(ignore_results, results)

    return (
        UnsubmittableServiceCheckResult(state, output, metrics)
        if ignore_results
        else SubmittableServiceCheckResult(state, output, metrics)
    )


def _aggregate_texts(
    ignore_results: Sequence[IgnoreResults],
    results: Sequence[CheckFunctionResult],
) -> str:
    summaries = [t for e in ignore_results if (t := str(e))]
    details: list[str] = []
    needs_marker = len(results) > 1

    def _add_state_marker(result_str: str, state_marker: str) -> str:
        return result_str if state_marker in result_str else result_str + state_marker

    for result_ in results:
        state_marker = state_markers[int(result_.state)] if needs_marker else ""
        if result_.summary:
            summaries.append(
                _add_state_marker(
                    result_.summary,
                    state_marker,
                )
            )
        details.append(
            _add_state_marker(
                result_.details,
                state_marker,
            )
        )

    if not summaries:
        count = len(details)
        summaries.append(
            "Everything looks OK - %d detail%s available" % (count, "" if count == 1 else "s")
        )
    return "\n".join([", ".join(summaries)] + details)


def _clamp(v: float | None) -> float | None:
    if v is None:
        return None
    if v > sys.float_info.max:
        return sys.float_info.max
    if v < -sys.float_info.max:
        return -sys.float_info.max
    return v


def _consume_check_results(subresults: FinalCheckResult) -> _Subresults:
    """Impedance matching between the Check API and the Check Engine."""
    ignore_results: list[IgnoreResults] = []
    results: list[CheckFunctionResult] = []
    perfdata: list[MetricTuple] = []
    parse_failures: list[ParseFailure] = []
    try:
        for subr in subresults:
            match subr:
                case IgnoreResults():
                    ignore_results.append(subr)
                case Metric() | MetricV3Unstable():
                    lower_levels = getattr(subr, "lower_levels", (None, None))
                    perfdata.append(
                        MetricTuple(
                            name=subr.name,
                            value=subr.value,
                            warn=_clamp(subr.levels[0]),
                            crit=_clamp(subr.levels[1]),
                            min_=_clamp(subr.boundaries[0]),
                            max_=_clamp(subr.boundaries[1]),
                            warn_lower=_clamp(lower_levels[0]),
                            crit_lower=_clamp(lower_levels[1]),
                        )
                    )
                case CheckFunctionResult():
                    results.append(subr)
                case ReportedParseFailure():
                    parse_failures.append(subr.failure)
    except IgnoreResultsError as exc:
        return _Subresults([IgnoreResults(str(exc))], perfdata, results, parse_failures)

    return _Subresults(ignore_results, perfdata, results, parse_failures)


def _get_monitoring_data_kwargs(
    host: MonitoredHost,
    providers: Mapping[HostKey, Provider],
    service: ConfiguredService,
    sections: Sequence[ParsedSectionName],
    source_type: SourceType | None = None,
    *,
    get_effective_host: Callable[[HostName, ServiceName, _Labels], HostName],
) -> tuple[Mapping[str, object], UnsubmittableServiceCheckResult]:
    # Mapping[str, object] stands for either
    #  * Mapping[HostName, Mapping[str, ParsedSectionContent | None]] for clusters, or
    #  * Mapping[str, ParsedSectionContent | None] otherwise.
    if source_type is None:
        source_type = (
            SourceType.MANAGEMENT
            if service.check_plugin_name.is_management_name()
            else SourceType.HOST
        )

    match host:
        case Cluster():
            nodes = _get_clustered_service_node_keys(
                host,
                source_type,
                service,
                get_effective_host=get_effective_host,
            )
            return (
                get_section_cluster_kwargs(
                    providers,
                    nodes,
                    sections,
                ),
                UnsubmittableServiceCheckResult.cluster_received_no_data(
                    [nk.hostname for nk in nodes]
                ),
            )
        case RealHost(name=host_name):
            return (
                get_section_kwargs(
                    providers,
                    HostKey(host_name, source_type),
                    sections,
                ),
                UnsubmittableServiceCheckResult.received_no_data(),
            )


def _get_clustered_service_node_keys(
    cluster: Cluster,
    source_type: SourceType,
    service: ConfiguredService,
    *,
    get_effective_host: Callable[[HostName, ServiceName, _Labels], HostName],
) -> Sequence[HostKey]:
    used_nodes = [
        nn
        for nn in cluster.nodes
        if cluster.name == get_effective_host(nn, service.description, service.labels)
    ] or cluster.nodes

    return [HostKey(nodename, source_type) for nodename in used_nodes]


def _report_parse_failures(
    parse_failures: Sequence[ParseFailure],
    host: MonitoredHost,
    service: ConfiguredService,
    *,
    plugin_kwargs: Mapping[str, object],
    snmp_backend: SNMPBackendEnum,
    get_agent_output: Callable[[], AgentRawData | None],
    debug: bool,
) -> Sequence[CheckFunctionResult]:
    """Create a crash report for every value the check function could not parse

    The error of each failure is raised again on its own, so that its crash report
    leads back to where the value was parsed. Its traceback is restored afterwards,
    so that every report of the same failure has the same traceback.
    The failures are already part of the results, so the returned results neither
    change the state of the service nor show up in its summary.
    """
    if parse_failures and debug:
        raise ExceptionGroup(
            "Check function received data it could not parse",
            [failure.exception for failure in parse_failures],
        )
    crash_reports = []
    for failure in parse_failures:
        parse_traceback = failure.exception.__traceback__
        try:
            raise failure.exception
        except Exception:
            crash_text = create_check_crash_dump(
                host.name,
                service.description,
                plugin_name=service.check_plugin_name,
                plugin_kwargs=plugin_kwargs,
                is_cluster=isinstance(host, Cluster),
                is_enforced=service.is_enforced,
                snmp_backend=snmp_backend,
                get_agent_output=get_agent_output,
                summary=f"Could not parse {failure.field!r}",
            )
        finally:
            failure.exception.__traceback__ = parse_traceback
        crash_reports.append(CheckFunctionResult(state=State.OK, notice=crash_text))
    return crash_reports


def get_aggregated_result(  # type: ignore[explicit-any]
    host: MonitoredHost,
    providers: Mapping[HostKey, Provider],
    service: ConfiguredService,
    plugin: CheckPluginAPI,
    check_function: Callable[..., _Subresults],
    *,
    get_parameters: Callable[[], Mapping[str, object]],
    get_agent_output: Callable[[], AgentRawData | None],
    get_effective_host: Callable[[HostName, ServiceName, _Labels], HostName],
    snmp_backend: SNMPBackendEnum,
    debug: bool,
) -> AggregatedResult:
    # Mostly API-specific error-handling around the check function.
    #
    # Note that errors are handled here and in the caller in
    # the `CheckResultErrorHandler`.  So we have nearly identical, nested
    # error handling in both places.  Here the slightly simplified structure:
    #
    # ```
    # try:
    #    try:
    #        return check_function(*args, **kwargs)
    #    except Timeout:
    #        raise
    #    except Exception:
    #        create_check_crash_dump(...)
    # except Timeout:
    #        ...  # handle timeout
    # except Exception:
    #    create_check_crash_dump(...)
    #
    # ```
    #
    # Now, that is not only a terrible code structure, that's also buggy.
    #
    # Indeed, whether to handle errors and how to handle them is only
    # the callers' business.  For example, crash reports should only be
    # created on errors when the caller is a core (CMC or Nagios) but *not*
    # on the command line.  Another example: `IgnoreResultsError` is a
    # Check API feature and of no concern for the check engine.
    #
    # Because it is the callers business, this *here* is the wrong place.
    # In principle, all the error handling should occur in the caller in
    # `CheckResultErrorHandler`.
    #
    # Because this function is written so creatively (early returns,
    # reraising some exceptions for to the caller, seemingly random
    # arguments passed to the crash report ...) and `CheckResultErrorHandler`
    # isn't much better, I couldn't find an easy solution on my own.
    #
    section_kws, error_result = _get_monitoring_data_kwargs(
        host,
        providers,
        service,
        plugin.sections,
        get_effective_host=get_effective_host,
    )
    if not section_kws:  # no data found
        return AggregatedResult(
            service=service,
            data_received=False,
            result=error_result,
            cache_info=None,
        )

    item_kw = {} if service.item is None else {"item": service.item}
    params_kw: dict[str, object] = {}

    check_result: ServiceCheckResult
    try:
        if plugin.check_default_parameters is not None:
            params_kw["params"] = get_parameters()
        subresults = check_function(**item_kw, **params_kw, **section_kws)
    except MKTimeout:
        raise
    except Exception:
        if debug:
            raise
        check_result = SubmittableServiceCheckResult(
            3,
            create_check_crash_dump(
                host.name,
                service.description,
                plugin_name=service.check_plugin_name,
                plugin_kwargs={**item_kw, **params_kw, **section_kws},
                is_cluster=isinstance(host, Cluster),
                is_enforced=service.is_enforced,
                snmp_backend=snmp_backend,
                get_agent_output=get_agent_output,
            ),
        )
    else:
        check_result = _aggregate_results(
            subresults,
            _report_parse_failures(
                subresults.parse_failures,
                host,
                service,
                plugin_kwargs={**item_kw, **params_kw, **section_kws},
                snmp_backend=snmp_backend,
                get_agent_output=get_agent_output,
                debug=debug,
            ),
        )

    def __iter(
        section_names: Iterable[ParsedSectionName], providers: Iterable[Provider]
    ) -> Iterable[ResolvedResult]:
        for provider in providers:
            yield from (
                resolved
                for section_name in section_names
                if (resolved := provider.resolve(section_name)) is not None
            )

    return AggregatedResult(
        service=service,
        data_received=True,
        result=check_result,
        cache_info=get_cache_info(
            tuple(
                cache_info
                for resolved in __iter(plugin.sections, providers.values())
                if (cache_info := resolved.cache_info) is not None
            )
        ),
    )


def _needs_postprocessing(params: object) -> bool:
    match params:
        case tuple(("cmk_postprocessed", str(), _)):
            return True
        case tuple() | list():
            return any(_needs_postprocessing(p) for p in params)
        case {"__injected__": _}:  # legacy "valuespec" case.
            return True
        case {**mapping}:
            return any(_needs_postprocessing(p) for p in mapping.values())
        case _:
            return False


@dataclass
class PostprocessingServiceConfig:
    only_from: Callable[[], None | str | list[str]]
    prediction: Callable[[], InjectedParameters]
    service_level: Callable[[], int]
    host_name: str
    service_name: str
    is_preview: bool


def postprocess_configuration(
    params: object,
    config: PostprocessingServiceConfig,
) -> object:
    """Postprocess configuration parameters.

    Parameters consisting of a 3-tuple with the first element being
    "cmk_postprocessed" and the second one one of several known string constants
    are postprocessed.

    This currently supports two ways to handle predictive levels.

    The "__injected__" case is legacy, the other case is the new one.
    Once the legacy case is removed, this can be simplified.

    Hopefully we can move this out of this scope entirely someday (and get
    rid of the recursion).
    """
    match params:
        case tuple(("cmk_postprocessed", "host_name", _)):
            return config.host_name
        case tuple(("cmk_postprocessed", "only_from", _)):
            return config.only_from()
        case tuple(("cmk_postprocessed", "predictive_levels", value)):
            return _postprocess_predictive_levels(value, config.prediction())
        case tuple(("cmk_postprocessed", "service_level", _)):
            return config.service_level()
        case tuple(("cmk_postprocessed", "service_name", _)):
            return config.service_name
        case tuple(("cmk_postprocessed", "is_preview", _)):
            return config.is_preview
        case tuple():
            return tuple(postprocess_configuration(v, config) for v in params)
        case list():
            return [postprocess_configuration(v, config) for v in params]
        case dict():  # check for legacy predictive levels :-(
            return {
                k: (
                    config.prediction().model_dump()
                    if k == "__injected__"
                    else postprocess_configuration(v, config)
                )
                for k, v in params.items()
            }
        case _:
            return params


def _postprocess_predictive_levels(
    params: dict, injected_p: InjectedParameters
) -> tuple[Literal["predictive"], tuple[str, float | None, tuple[float, float] | None]]:
    match params:
        case {
            "__reference_metric__": str() as metric,
            "__direction__": "upper" | "lower" as direction,
            **raw_prediction_params,
        }:
            return (
                "predictive",
                (
                    metric,
                    *lookup_predictive_levels(
                        metric,
                        direction,
                        PredictionParameters.model_validate(raw_prediction_params),
                        injected_p,
                    ),
                ),
            )
        case _:
            raise ValueError(f"Invalid predictive levels: {params!r}")


class DiscoveryPluginMapper(Mapping[CheckPluginName, DiscoveryPlugin]):
    # See comment to SectionPluginMapper.
    def __init__(
        self,
        *,
        discovery_config: ABCDiscoveryConfig,
        check_plugins: Mapping[CheckPluginName, CheckPluginAPI],
    ) -> None:
        super().__init__()
        self._discovery_config: Final = discovery_config
        self._check_plugins: Final = check_plugins

    @override
    def __getitem__(self, __key: CheckPluginName) -> DiscoveryPlugin:
        # `get_check_plugin()` is not an error.  Both check plug-ins and
        # discovery are declared together in the check API.
        plugin = agent_based_register.get_check_plugin(__key, self._check_plugins)
        if plugin is None:
            raise KeyError(__key)

        def __discovery_function(
            check_plugin_name: CheckPluginName, *args: object, **kw: object
        ) -> Iterable[AutocheckEntry]:
            # Deal with impededance mismatch between check API and check engine.
            yield from (
                AutocheckEntry(
                    check_plugin_name=check_plugin_name,
                    item=service.item,
                    parameters=service.parameters,
                    service_labels={label.name: label.value for label in service.labels},
                )
                for service in plugin.discovery_function(*args, **kw)
            )

        return DiscoveryPlugin(
            sections=plugin.sections,
            function=__discovery_function,
            parameters=_make_discovery_parameters_getter(
                discovery_config=self._discovery_config,
                check_plugin_name=plugin.name,
                default_parameters=plugin.discovery_default_parameters,
                ruleset_name=plugin.discovery_ruleset_name,
                ruleset_type=plugin.discovery_ruleset_type,
            ),
        )

    @override
    def __iter__(self) -> Iterator[CheckPluginName]:
        return iter(self._check_plugins)

    @override
    def __len__(self) -> int:
        return len(self._check_plugins)


def _make_discovery_parameters_getter(
    discovery_config: ABCDiscoveryConfig,
    check_plugin_name: CheckPluginName,
    *,
    default_parameters: Mapping[str, object] | None,
    ruleset_name: RuleSetName | None,
    ruleset_type: Literal["all", "merged"],
) -> Callable[[HostName], None | Parameters | list[Parameters]]:
    def get_discovery_parameters(host_name: HostName) -> None | Parameters | list[Parameters]:
        params = get_plugin_parameters(
            host_name,
            discovery_config,
            default_parameters=default_parameters,
            ruleset_name=ruleset_name,
            ruleset_type=ruleset_type,
        )

        #
        # We have to add an artificial parameter, the host name.
        # We really should rewrite the logwatch plugins :-(
        #
        if str(check_plugin_name) not in {
            "logwatch_ec",
            "logwatch_ec_single",
            "logwatch",
            "logwatch_groups",
        }:
            return params

        if params is None:
            return Parameters({"host_name": host_name})
        if isinstance(params, Parameters):  # we don't need this case, but let's be consistent.
            return Parameters({**params, "host_name": host_name})
        return [Parameters({**p, "host_name": host_name}) for p in params]

    return get_discovery_parameters
