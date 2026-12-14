#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

import abc
import ast
import contextlib
import copy
import functools
import hashlib
import logging
import re
import socket
import sys
import time
import warnings
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast, Literal, override, Self

import cmk.ccc.translations

# It's OK to import centralized config load logic
import cmk.ec.export as ec  # astrein: disable=module-layers
import cmk.mkp_tool
import cmk.utils.paths
import cmk.utils.render
from cmk.ccc import store
from cmk.ccc.exceptions import MKGeneralException, MKTimeout
from cmk.ccc.hostaddress import HostName
from cmk.ccc.regex import RegexFutureWarning
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.gui import forms, hooks, log, sites, watolib
from cmk.gui.breadcrumb import Breadcrumb, BreadcrumbItem
from cmk.gui.config import active_config, Config
from cmk.gui.customer import customer_api, SCOPE_GLOBAL
from cmk.gui.exceptions import MKUserError
from cmk.gui.form_specs.generators.host_address import HostAddressValidator
from cmk.gui.form_specs.generators.log_level import LogLevelChoice as FSLogLevelChoice
from cmk.gui.form_specs.generators.snmp_credentials import create_snmp_credentials
from cmk.gui.form_specs.unstable import OptionalChoice
from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
)
from cmk.gui.form_specs.unstable.legacy_converter import Tuple as FSTuple
from cmk.gui.form_specs.unstable.validators import id_validators, validate_ip_network
from cmk.gui.hooks import request_memoize
from cmk.gui.htmllib.generator import ClickAction, HTMLWriter, TSFunctionCall
from cmk.gui.htmllib.html import html
from cmk.gui.htmllib.type_defs import RequireConfirmation
from cmk.gui.http import request
from cmk.gui.i18n import _, _l, ungettext
from cmk.gui.logged_in import user
from cmk.gui.page_menu import (
    get_search_expression,
    make_confirmed_form_submit_link,
    make_simple_form_page_menu,
    make_simple_link,
    PageMenu,
    PageMenuDropdown,
    PageMenuEntry,
    PageMenuSearch,
    PageMenuTopic,
)
from cmk.gui.pages import PageContext
from cmk.gui.permissions import Permission, PermissionRegistry
from cmk.gui.rule_specs.legacy_converter import convert_dictionary_formspec_to_valuespec
from cmk.gui.search.matchers import (
    ABCMatchItemGenerator,
    MatchItem,
    MatchItemConfig,
    MatchItemGeneratorRegistry,
    MatchItems,
)
from cmk.gui.site_config import enabled_sites
from cmk.gui.table import table_element, table_search_term
from cmk.gui.type_defs import ActionResult
from cmk.gui.user_sites import activation_sites, get_event_console_site_choices
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.valuespec import (
    Age,
    Alternative,
    CascadingDropdown,
    CascadingDropdownChoice,
    Checkbox,
    Dictionary,
    DictionaryEntry,
    DictionaryModel,
    DropdownChoice,
    DualListChoice,
    FixedValue,
    ID,
    Integer,
    IPAddress,
    IPNetwork,
    ListChoice,
    ListOf,
    Migrate,
    MigrateNotUpdated,
    Optional,
    RegExp,
    rule_option_elements,
    TextInput,
    Transform,
    Tuple,
)
from cmk.gui.wato import (
    ContactGroupSelection,
    MainModuleTopicEvents,
    sorted_contact_group_choices,
)
from cmk.gui.watolib.audit_log import log_audit
from cmk.gui.watolib.config_domain_name import (
    ABCConfigDomain,
    config_domain_registry,
    ConfigDomainRegistry,
    ConfigVariable,
    ConfigVariableGroup,
    ConfigVariableGroupRegistry,
    ConfigVariableRegistry,
    EVENT_CONSOLE,
)
from cmk.gui.watolib.config_domains import ConfigDomainGUI, ConfigDomainOMD
from cmk.gui.watolib.config_sync import (
    ReplicationPath,
    ReplicationPathRegistry,
    ReplicationPathType,
)
from cmk.gui.watolib.config_variable_groups import (
    ConfigVariableGroupNotifications,
    ConfigVariableGroupSiteManagement,
    ConfigVariableGroupUserInterface,
    ConfigVariableGroupWATO,
)
from cmk.gui.watolib.global_settings import (
    make_pending_changes,
)
from cmk.gui.watolib.host_attributes import CollectedHostAttributes
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.main_menu import ABCMainModule, MainModuleRegistry, MainModuleTopic
from cmk.gui.watolib.mode import mode_url, ModeRegistry, redirect, WatoMode
from cmk.gui.watolib.notification_parameter import (
    NotificationParameter,
    NotificationParameterRegistry,
)
from cmk.gui.watolib.pending_changes import Change, ChangeScope, PendingChanges
from cmk.gui.watolib.rulespec_groups import (
    RulespecGroupHostsMonitoringRulesVarious,
    RulespecGroupMonitoringConfigurationVarious,
)
from cmk.gui.watolib.rulespecs import (
    HostRulespec,
    RulespecGroup,
    RulespecGroupRegistry,
    RulespecRegistry,
    ServiceRulespec,
)
from cmk.gui.watolib.sample_config import (
    SampleConfigGenerator,
    SampleConfigGeneratorRegistry,
)
from cmk.gui.watolib.sites import load_site_globals
from cmk.gui.watolib.translation import translation_form_spec_elements
from cmk.livestatus_client import (
    ECCreate,
    ECResetCounters,
    ECSwitchMode,
    LivestatusClient,
    LocalConnection,
    MKLivestatusConfigError,
    MKLivestatusSocketError,
    SiteConfigurations,
)
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.rulesets.internal.form_specs import (
    DictionaryExtended,
    MultipleChoiceElementExtended,
    MultipleChoiceExtended,
    SingleChoiceElementExtended,
    SingleChoiceExtended,
)
from cmk.rulesets.v1 import form_specs as fs
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    DefaultValue,
    DictElement,
    InvalidElementMode,
    InvalidElementValidator,
    String,
    validators,
)
from cmk.rulesets.v1.form_specs import (
    Integer as FSInteger,
)
from cmk.rulesets.v1.form_specs import (
    List as FSList,
)
from cmk.web.utils.choices import Choice
from cmk.web.utils.confirm_links import make_confirm_delete_link
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.doc_references import DocReference
from cmk.web.utils.flashed_messages import flash
from cmk.web.utils.html import HTML
from cmk.web.utils.icons import DynamicIcon, IconNames, StaticIcon
from cmk.web.utils.permission_verification import PermissionName
from cmk.web.utils.urls import (
    HTTPVariable,
    makeactionuri_contextless,
    makeuri_contextless,
    makeuri_contextless_rulespec_group,
)

# The import is lazy: the MIB compiler adds about 4 MB to every process importing it, and
# every process loading the GUI imports this module. This way it is only loaded when an
# uploaded MIB gets compiled.
lazy from cmk.ec.mib_compiler import MibCompiler  # astrein: disable=module-layers

from ._rulespecs import RulespecLogwatchEC
from .config_domain import ConfigDomainEventConsole
from .defines import syslog_facilities, syslog_priorities
from .helpers import (
    action_choices,
    dissolve_mkp_proxies,
    rule_editor_vars,
    rule_pack_editor_vars,
    RulePackRef,
    RuleRef,
    rules_with_editor_vars,
    service_levels,
)
from .mib_upload import CompileMib, defined_module_name, upload_mibs
from .permission_section import PERMISSION_SECTION_EVENT_CONSOLE


def register(
    permission_registry: PermissionRegistry,
    sample_config_generator_registry: SampleConfigGeneratorRegistry,
    mode_registry: ModeRegistry,
    main_module_registry: MainModuleRegistry,
    config_domain_registry: ConfigDomainRegistry,
    save_active_config: Callable[[], None],
    config_var_group_registry: ConfigVariableGroupRegistry,
    config_var_registry: ConfigVariableRegistry,
    rulespec_group_registry: RulespecGroupRegistry,
    rulespec_registry: RulespecRegistry,
    match_item_generator_registry: MatchItemGeneratorRegistry,
    notification_parameter_registry: NotificationParameterRegistry,
    replication_path_registry: ReplicationPathRegistry,
) -> None:
    sample_config_generator_registry.register(SampleConfigGeneratorECSampleRulepack)

    mode_registry.register(ModeEventConsoleRulePacks)
    mode_registry.register(ModeEventConsoleRules)
    mode_registry.register(ModeEventConsoleEditRulePack)
    mode_registry.register(ModeEventConsoleEditRule)
    mode_registry.register(ModeEventConsoleStatus)
    mode_registry.register(ModeEventConsoleMIBs)
    mode_registry.register(ModeEventConsoleUploadMIBs)

    main_module_registry.register(MainModuleEventConsole)
    main_module_registry.register(MainModuleEventConsoleRules)

    config_domain_registry.register(ConfigDomainEventConsole(save_active_config))
    config_var_group_registry.register(ConfigVariableGroupEventConsoleGeneric)
    config_var_group_registry.register(ConfigVariableGroupEventConsoleLogging)
    config_var_group_registry.register(ConfigVariableGroupEventConsoleSNMP)
    config_var_registry.register(ConfigVariableEventConsole)
    config_var_registry.register(ConfigVariableEventConsoleRemoteStatus)
    config_var_registry.register(ConfigVariableEventConsoleReplication)
    config_var_registry.register(ConfigVariableEventConsoleRetentionInterval)
    config_var_registry.register(ConfigVariableEventConsoleHousekeepingInterval)
    config_var_registry.register(ConfigVariableEventConsoleStatisticsInterval)
    config_var_registry.register(ConfigVariableEventConsoleLogMessages)
    config_var_registry.register(ConfigVariableEventConsoleRuleOptimizer)
    config_var_registry.register(ConfigVariableEventConsoleActions)
    config_var_registry.register(ConfigVariableEventConsoleArchiveOrphans)
    config_var_registry.register(ConfigVariableHostnameTranslation)
    config_var_registry.register(ConfigVariableEventConsoleEventLimit)
    config_var_registry.register(ConfigVariableEventConsoleHistoryRotation)
    config_var_registry.register(ConfigVariableEventConsoleHistoryLifetime)
    config_var_registry.register(ConfigVariableEventConsoleSocketQueueLength)
    config_var_registry.register(ConfigVariableEventConsoleEventSocketQueueLength)
    config_var_registry.register(ConfigVariableEventConsoleTranslateSNMPTraps)
    config_var_registry.register(ConfigVariableEventConsoleSNMPCredentials)
    config_var_registry.register(ConfigVariableEventConsoleDebugRules)
    config_var_registry.register(ConfigVariableEventConsoleLogLevel)
    config_var_registry.register(ConfigVariableEventLogRuleHits)
    config_var_registry.register(ConfigVariableEventConsoleConnectTimeout)
    config_var_registry.register(ConfigVariableEventConsolePrettyPrintRules)
    config_var_registry.register(ConfigVariableEventConsoleNotifyContactgroup)
    config_var_registry.register(ConfigVariableEventConsoleNotifyRemoteHost)
    config_var_registry.register(ConfigVariableEventConsoleNotifyFacility)
    config_var_registry.register(ConfigVariableEventConsoleServiceLevels)
    config_var_registry.register(ConfigVariableEventConsoleSqliteHousekeepingInterval)
    config_var_registry.register(ConfigVariableEventConsoleSqliteFreelistSize)

    rulespec_group_registry.register(RulespecGroupEventConsole)
    rulespec_registry.register(ECEventLimitRulespec)
    rulespec_registry.register(ActiveCheckMKEventsRulespec)
    rulespec_registry.register(ExtraHostConfECSLRulespec)
    rulespec_registry.register(ExtraServiceConfECSLRulespec)
    rulespec_registry.register(ExtraHostConfECContact)
    rulespec_registry.register(ExtraServiceConfECContact)
    rulespec_registry.register(RulespecLogwatchEC)

    register_permissions(permission_registry)

    match_item_generator_registry.register(MatchItemEventConsole)

    notification_parameter_registry.register(
        NotificationParameter(
            ident="mkeventd",
            spec=lambda: convert_dictionary_formspec_to_valuespec(form_spec),
            form_spec=form_spec,
        )
    )

    hooks.register_builtin("pre-activate-changes", mkeventd_update_notification_configuration)

    ec_paths = ec.create_paths(cmk.utils.paths.omd_root)
    replication_path_registry.register(
        ReplicationPath.make(
            ty=ReplicationPathType.DIR,
            ident="mkeventd",
            site_path=str(ec_paths.rule_pack_dir.value.relative_to(cmk.utils.paths.omd_root)),
        )
    )

    replication_path_registry.register(
        ReplicationPath.make(
            ty=ReplicationPathType.DIR,
            ident="mkeventd_mkp",
            site_path=str(ec_paths.mkp_rule_pack_dir.value.relative_to(cmk.utils.paths.omd_root)),
        )
    )


def register_permissions(permission_registry: PermissionRegistry) -> None:
    permission_registry.register(ConfigureECPermission)
    permission_registry.register(ConfigureECRulesPermission)
    permission_registry.register(ActivateECPermission)
    permission_registry.register(SwitchSlaveReplicationPermission)


def _no_livestatus_connection_message(site_id: SiteId) -> str:
    """Explains why the GUI has no Livestatus connection to a site, as far as the GUI knows it"""
    if user.is_site_disabled(site_id):
        return _(
            "The GUI has no Livestatus connection to site %(site)s, because the site is disabled "
            'in the "Site status" snap-in.'
        ) % {"site": site_id}
    if dead_site := sites.live().dead_sites().get(site_id):
        return _("The GUI has no Livestatus connection to site %(site)s: %(error)s") % {
            "site": site_id,
            "error": dead_site["exception"],
        }
    return _("The GUI has no Livestatus connection to site %(site)s.") % {"site": site_id}


class _SiteLivestatus:
    """Sends Livestatus queries to a single site"""

    def __init__(self, site_id: SiteId) -> None:
        self._site_id = site_id

    def query(self, query: str) -> Sequence[Sequence[Any]]:
        # The GUI has no connection to its own site if the user disabled it in the site status
        # snap-in, so query the local site directly.
        if self._site_id == omd_site():
            return LocalConnection().query(query)
        # Restricting a query via sites.only_sites() silently returns no rows if the GUI has no
        # connection to the site, e.g. because it is down or disabled, so fail loudly instead.
        try:
            connection = sites.live().get_connection(self._site_id)
        except KeyError:
            raise MKGeneralException(_no_livestatus_connection_message(self._site_id)) from None
        return connection.query(query)


class _TimePeriodsUnavailable(MKGeneralException):
    pass


def _timeout_causing(exception: BaseException) -> MKTimeout | None:
    """Returns the timeout which caused an exception, e.g. one the Livestatus client turned into an
    error of its own"""
    seen: set[int] = set()
    cause: BaseException | None = exception
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, MKTimeout):
            return cause
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return None


class _SiteTimePeriods:
    """Tells whether time periods of a site are active, giving up after the first failed query"""

    def __init__(self, site_id: SiteId) -> None:
        self._time_periods = ec.TimePeriods(log.logger, _SiteLivestatus(site_id))
        self._error: str | None = None

    def active(self, name: ec.TimeperiodName) -> bool:
        # Querying again for every rule could mean waiting for a timeout every time.
        if self._error is not None:
            raise _TimePeriodsUnavailable(self._error)
        try:
            return self._time_periods.active(name)
        except MKTimeout:
            raise
        except Exception as e:
            # The Livestatus client turns e.g. a request timeout into an error of its own.
            if (timeout := _timeout_causing(e)) is not None:
                raise timeout from None
            self._error = str(e)
            raise _TimePeriodsUnavailable(self._error) from e


@dataclass(frozen=True)
class RuleMatch:
    result: ec.MatchSuccess
    outcome: ec.MatchOutcome


@dataclass(frozen=True)
class UnknownMatch(ec.MatchFailure):
    """The simulator can't tell whether a rule matches, unlike the Event Console of the site"""


@dataclass(frozen=True)
class RulePackMatch:
    matching_rules: int
    # Like in the Event Console, the first matching rule decides what happens.
    first_match: RuleMatch | None
    # One of these rules before the first match might match and decide instead.
    unknown_matches: Sequence[UnknownMatch]


class EventSimulator:
    """Matches a simulated event against rules like the Event Console of the simulated site"""

    def __init__(
        self,
        event: ec.Event,
        site_configs: SiteConfigurations,
        hostname_translation: cmk.ccc.translations.TranslationOptions,
        edition: Edition,
    ) -> None:
        # Like the Event Console, match against the translated host name.
        self._event = event.copy()
        self._event["host"] = ec.translate_event_host(hostname_translation, event["host"])
        self._site_config = site_configs[event["site"]]
        self._rule_matcher = ec.RuleMatcher(
            logger=None,
            # Match against the site the event is simulated for, not the one running the GUI.
            omd_site_id=event["site"],
            is_active_time_period=_SiteTimePeriods(event["site"]).active,
        )
        self._edition = edition

    @classmethod
    def for_event(cls, event: ec.Event, site_configs: SiteConfigurations, edition: Edition) -> Self:
        """Creates a simulator with the host name translation of the simulated site"""
        return cls(
            event, site_configs, hostname_translation_of_site(event["site"], site_configs), edition
        )

    def match_rule(self, rule_pack: ec.ECRulePack, rule: ec.Rule) -> ec.MatchResult:
        if self._edition is Edition.ULTIMATEMT:
            rule_customer_id = (
                rule_pack["customer"]
                if "customer" in rule_pack
                else rule.get("customer", SCOPE_GLOBAL)
            )
            site_customer_id = customer_api().get_customer_id(self._site_config)
            if rule_customer_id not in (SCOPE_GLOBAL, site_customer_id):
                return ec.MatchFailure(reason=_("Wrong customer"))

        # The Event Console ignores rules it can't compile, and errors while matching mean no match.
        # A request timeout must still abort the page, though.
        try:
            active_rule = ec.compile_active_rule(rule_pack, rule)
        except MKTimeout:
            raise
        except Exception as e:
            return ec.MatchFailure(reason=_("Cannot compile the rule: %(error)s") % {"error": e})
        if isinstance(active_rule, str):
            return ec.MatchFailure(reason=active_rule)
        try:
            return self._match_compiled_rule(active_rule)
        except MKTimeout:
            raise
        except Exception as e:
            log.logger.exception(
                "Cannot match rule %(pack)s/%(rule_id)s against the simulated event",
                {"pack": active_rule["pack"], "rule_id": active_rule["id"]},
            )
            return ec.MatchFailure(reason=_("Cannot match the rule: %(error)s") % {"error": e})

    def _match_compiled_rule(self, rule: ec.Rule) -> ec.MatchResult:
        try:
            return self._rule_matcher.event_rule_matches(rule, self._event)
        except _TimePeriodsUnavailable as e:
            # The Event Console of the site knows its time periods, though, so the simulator can
            # only tell whether the rule matches if that doesn't depend on them. The failed query is
            # logged already.
            if_active = self._match_assuming_time_periods(rule, active=True)
            if_inactive = self._match_assuming_time_periods(rule, active=False)
            if isinstance(if_active, ec.MatchSuccess) is isinstance(if_inactive, ec.MatchSuccess):
                return if_active
            return UnknownMatch(
                reason=_("Cannot look up the time periods: %(error)s") % {"error": e}
            )

    def _match_assuming_time_periods(self, rule: ec.Rule, *, active: bool) -> ec.MatchResult:
        """Matches the rule as if all time periods were active or all were inactive"""
        return ec.RuleMatcher(
            logger=None,
            omd_site_id=self._event["site"],
            is_active_time_period=lambda _name: active,
        ).event_rule_matches(rule, self._event)

    def match_rule_pack(self, rule_pack: ec.ECRulePack) -> RulePackMatch:
        matching_rules = 0
        first_match: RuleMatch | None = None
        unknown_matches: list[UnknownMatch] = []
        for rule in rule_pack["rules"]:
            result = self.match_rule(rule_pack, rule)
            if isinstance(result, ec.MatchSuccess):
                matching_rules += 1
                if first_match is None:
                    first_match = RuleMatch(result, ec.match_outcome(rule, result))
            elif isinstance(result, UnknownMatch) and first_match is None:
                unknown_matches.append(result)
        return RulePackMatch(matching_rules, first_match, tuple(unknown_matches))

    def has_decisive_match(self, rule_packs: Iterable[ec.ECRulePack]) -> bool:
        """Tells whether a rule of the rule packs decides what happens, like in the Event Console"""
        return any(
            (first_match := self.match_rule_pack(rule_pack).first_match) is not None
            and first_match.outcome is not ec.MatchOutcome.SKIP_PACK
            for rule_pack in rule_packs
        )


def hostname_translation_of_site(
    site_id: SiteId, site_configs: SiteConfigurations
) -> cmk.ccc.translations.TranslationOptions:
    """Returns the host name translation the Event Console of the given site uses"""
    # Only the configuration of the local Event Console is available with all its files, including
    # the ones written by hand, which override the ones of Setup.
    if site_id == omd_site():
        return ec.load_config_to_activate(ec.create_paths(cmk.utils.paths.omd_root))[
            "hostname_translation"
        ]
    site_globals = load_site_globals(site_configs, site_id)
    if "hostname_translation" in site_globals:
        return cast(cmk.ccc.translations.TranslationOptions, site_globals["hostname_translation"])
    # Without a site-specific setting, the site inherits the global one, which in turn falls back to
    # the built-in default. The host name translation is a global setting of the Event Console only,
    # so don't determine the defaults of all configuration domains, which would e.g. run an
    # automation of the core.
    ec_domain = config_domain_registry[EVENT_CONSOLE]
    return cast(
        cmk.ccc.translations.TranslationOptions,
        {**ec_domain.default_globals(), **ec_domain.load()}["hostname_translation"],
    )


def message_match_groups_text(result: ec.MatchSuccess) -> str:
    """Returns the groups of the message text pattern which decided the match as text"""
    # Like the Event Console, treat groups which didn't take part in the match as empty.
    groups = (
        result.match_groups.get("match_groups_message_ok", ())
        if result.cancelling
        else result.match_groups.get("match_groups_message", ())
    )
    return ",".join(g or _("(empty)") for g in groups) if groups is not False else ""


# .
#   .--ValueSpecs----------------------------------------------------------.
#   |        __     __    _            ____                                |
#   |        \ \   / /_ _| |_   _  ___/ ___| _ __   ___  ___ ___           |
#   |         \ \ / / _` | | | | |/ _ \___ \| '_ \ / _ \/ __/ __|          |
#   |          \ V / (_| | | |_| |  __/___) | |_) |  __/ (__\__ \          |
#   |           \_/ \__,_|_|\__,_|\___|____/| .__/ \___|\___|___/          |
#   |                                       |_|                            |
#   +----------------------------------------------------------------------+
#   | Declarations of the structure of rules and actions                   |
#   '----------------------------------------------------------------------'

MACROS_AND_VARS = [
    ("ID", _l("Event ID")),
    ("COUNT", _l("Number of occurrences")),
    ("TEXT", _l("Message text")),
    ("FIRST", _l("Time of the first occurrence (timestamp)")),
    ("LAST", _l("Time of the most recent occurrence")),
    ("COMMENT", _l("Event comment")),
    ("SL", _l("Service level")),
    ("HOST", _l("Host name (as sent by syslog)")),
    ("ORIG_HOST", _l("Original host name when host name has been rewritten, empty otherwise")),
    ("CONTACT", _l("Contact information")),
    ("APPLICATION", _l("Syslog tag / Application")),
    ("PID", _l("Process ID of the origin process")),
    ("PRIORITY", _l("Syslog Priority")),
    ("FACILITY", _l("Syslog Facility")),
    ("RULE_ID", _l("ID of the rule")),
    ("STATE", _l("State of the event (0/1/2/3)")),
    ("PHASE", _l("Phase of the event (open in normal situations, closed when cancelling)")),
    ("OWNER", _l("Owner of the event")),
    ("MATCH_GROUPS", _l("Text groups from regular expression match, separated by spaces")),
    ("MATCH_GROUP_1", _l("Text of the first match group from expression match")),
    ("MATCH_GROUP_2", _l("Text of the second match group from expression match")),
    (
        "MATCH_GROUP_3",
        _l("Text of the third match group from expression match (and so on...)"),
    ),
]


def _macros_and_vars_list(key_format: Callable[[str], str]) -> str:
    return str(
        HTMLWriter.render_ul(
            HTML.empty().join(
                HTMLWriter.render_li(HTMLWriter.render_tt(key_format(name)) + ": " + str(desc))
                for name, desc in MACROS_AND_VARS
            )
        )
    )


def _macros_help() -> Help:
    return Help(
        "Text-body of the email to send. The following macros will be substituted by value "
        "from the actual event:%(macros)s"
    ) % {"macros": _macros_and_vars_list(lambda name: f"${name}$")}


def _vars_help() -> Help:
    return Help(
        "This script will be executed using the BASH shell. If it still runs after a minute, "
        "the Event Console kills it, together with the processes it started, unless they run in "
        "a process group of their own, e.g. started with <tt>setsid</tt>. As the Event Console "
        "waits for the output of the script, too, start a lengthy task in the background, with "
        "its output redirected, e.g. <tt>command >/dev/null 2>&1 &</tt>. This information is "
        "available as environment variables:%(variables)s"
    ) % {"variables": _macros_and_vars_list(lambda name: f"CMK_{name}")}


def _validate_referenced_action_ids(actions: Sequence[Mapping[str, object]]) -> None:
    action_ids = [action["id"] for action in actions]
    for rule_pack in ec.load_rule_packs(ec.create_paths(cmk.utils.paths.omd_root)):
        for rule in rule_pack["rules"]:
            for action_id in rule.get("actions", []):
                if action_id not in action_ids + ["@NOTIFY"]:
                    raise validators.ValidationError(
                        Message(
                            "You are missing the action with the ID %(action_id)s, "
                            "which is still used in some rules."
                        )
                        % {"action_id": action_id}
                    )


def _fs_fixed_true(
    title: Title, label: Label, help_text: Help | None = None
) -> TransformDataForLegacyFormatOrRecomposeFunction:
    def from_disk(value: object) -> bool:
        if value is not True:
            raise ValueError(f"Expected True, got {value!r}")
        return value

    return TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=fs.FixedValue(value=True, title=title, label=label, help_text=help_text),
        from_disk=from_disk,
        to_disk=lambda value: value,
    )


_SNMPV3_TAG_BY_TUPLE_LENGTH = {2: "noAuthNoPriv", 4: "authNoPriv", 6: "authPriv"}


def _reject_mismatching_snmpv3_tag(value: object) -> object:
    if isinstance(value, tuple) and (
        not value or _SNMPV3_TAG_BY_TUPLE_LENGTH.get(len(value)) != value[0]
    ):
        raise ValueError(f"SNMPv3 credentials {value!r} carry the wrong security level tag")
    return value


class RuleState(CascadingDropdown):
    def __init__(
        self,
        title: str,
        help: str,  # noqa: A002
        default_value: int,
    ) -> None:
        choices: list[CascadingDropdownChoice] = [
            (0, _("OK")),
            (1, _("WARN")),
            (2, _("CRIT")),
            (3, _("UNKNOWN")),
            (-1, _("(set by syslog)")),
            (
                "text_pattern",
                _("(set by message text)"),
                Dictionary(
                    elements=[
                        (
                            "2",
                            RegExp(
                                title=_("CRIT pattern"),
                                help=_(
                                    "When the given regular expression (infix search) matches "
                                    "the events state is set to CRITICAL."
                                ),
                                size=64,
                                mode=RegExp.infix,
                            ),
                        ),
                        (
                            "1",
                            RegExp(
                                title=_("WARN Pattern"),
                                help=_(
                                    "When the given regular expression (infix search) matches "
                                    "the events state is set to WARNING."
                                ),
                                size=64,
                                mode=RegExp.infix,
                            ),
                        ),
                        (
                            "0",
                            RegExp(
                                title=_("OK Pattern"),
                                help=_(
                                    "When the given regular expression (infix search) matches "
                                    "the events state is set to OK."
                                ),
                                size=64,
                                mode=RegExp.infix,
                            ),
                        ),
                    ],
                    help=_(
                        "Individual patterns matching the text (which must have been matched by "
                        'the generic "text to match pattern" before) which set the state of the '
                        "generated event depending on the match.<br><br>"
                        "First the CRITICAL pattern is tested, then WARNING and OK at last. "
                        "When none of the patterns matches, the events state is set to UNKNOWN."
                    ),
                ),
            ),
        ]
        CascadingDropdown.__init__(
            self, choices=choices, title=title, help=help, default_value=default_value
        )


def vs_mkeventd_rule_pack(elements: list[DictionaryEntry]) -> Dictionary:
    """The form of the properties of a rule pack, with the elements of _rule_pack_elements()"""
    return Dictionary(
        title=_("Rule pack properties"),
        render="form",
        elements=elements,
        optional_keys=["customer"],
    )


def _rule_pack_elements(
    edition: Edition, fixed_id: str | None = None, fixed_title: str | None = None
) -> list[DictionaryEntry]:
    elements: list[DictionaryEntry] = []
    if fixed_id:
        elements.append(
            (
                "id",
                FixedValue(
                    value=fixed_id,
                    title=_("Rule pack ID"),
                    help=_("The ID of an exported rule pack cannot be modified."),
                ),
            )
        )
    else:
        elements.append(
            (
                "id",
                ID(
                    title=_("Rule pack ID"),
                    help=_("A unique ID of this rule pack."),
                    allow_empty=False,
                    size=12,
                ),
            )
        )

    if fixed_title:
        elements.append(
            (
                "title",
                FixedValue(
                    value=fixed_title,
                    title=_("Title"),
                    help=_("The title of an exported rule pack cannot be modified."),
                ),
            )
        )
    else:
        elements.append(
            (
                "title",
                TextInput(
                    title=_("Title"),
                    help=_("A descriptive title for this rule pack"),
                    allow_empty=False,
                    size=64,
                ),
            ),
        )

    elements.append(
        (
            "disabled",
            Checkbox(
                title=_("Disable"),
                label=_("Currently disable execution of all rules in the pack"),
            ),
        ),
    )

    if edition is Edition.ULTIMATEMT:
        elements += customer_api().customer_choice_element(deflt=SCOPE_GLOBAL)

    return elements


def _vs_mkeventd_rule(
    site_configs: SiteConfigurations, edition: Edition, customer: str | None = None
) -> Dictionary:
    elements = [
        (
            "id",
            ID(
                title=_("Rule ID"),
                help=_(
                    "A unique ID of this rule. Each event will remember the rule "
                    "it was classified with by its rule ID."
                ),
                allow_empty=False,
                size=24,
            ),
        ),
    ] + rule_option_elements()

    if edition is Edition.ULTIMATEMT:
        if customer:
            # Enforced by rule pack
            elements += [
                (
                    "customer",
                    FixedValue(
                        value=customer,
                        title=_("Customer"),
                        totext="{} ({})".format(
                            customer_api().get_customer_name_by_id(customer),
                            _("Set by rule pack"),
                        ),
                    ),
                ),
            ]
        else:
            elements += customer_api().customer_choice_element()

    elements += [
        (
            "drop",
            DropdownChoice(
                title=_("Rule type"),
                choices=[
                    (False, _("Normal operation - process message according to action settings")),
                    (True, _("Do not perform any action, drop this message, stop processing")),
                    (
                        "skip_pack",
                        _("Skip this rule pack, continue rule execution with next rule pack"),
                    ),
                ],
                help=_(
                    "With this option you can implement rules that rule out certain message from the "
                    "procession totally. Either you can totally abort further rule execution, or "
                    "you can skip just the current rule pack and continue with the next one."
                ),
            ),
        ),
        (
            "state",
            RuleState(
                title=_("State"),
                help=_("The monitoring state that this event will trigger."),
                default_value=-1,
            ),
        ),
        (
            "sl",
            Dictionary(
                title=_("Service level"),
                optional_keys=False,
                elements=[
                    (
                        "value",
                        DropdownChoice(
                            title=_("Value"),
                            choices=service_levels,
                            prefix_values=True,
                            help=_("The default/fixed service level to use for this rule."),
                        ),
                    ),
                    (
                        "precedence",
                        DropdownChoice(
                            title=_("Precedence"),
                            choices=[
                                ("message", _("Keep service level from message (if available)")),
                                ("rule", _("Always use service level from rule")),
                            ],
                            help=_(
                                "Here, you can specify which service level will be used when "
                                "the incoming message already carries a service level."
                            ),
                            default_value="message",
                        ),
                    ),
                ],
            ),
        ),
        (
            "contact_groups",
            Dictionary(
                title=_("Contact groups"),
                elements=[
                    (
                        "groups",
                        ListOf(
                            valuespec=ContactGroupSelection(),
                            title=_("Contact groups"),
                            movable=False,
                        ),
                    ),
                    (
                        "notify",
                        Checkbox(
                            title=_("Use in notifications"),
                            label=_("Use in notifications"),
                            help=_(
                                "Also use these contact groups in eventually notifications created by "
                                "this rule. Historically this option only affected the visibility in the "
                                "GUI and <i>not</i> notifications. New rules will enable this option "
                                "automatically, existing rules have this disabled by default."
                            ),
                            default_value=True,
                        ),
                    ),
                    (
                        "precedence",
                        DropdownChoice(
                            title=_("Precedence of contact groups"),
                            choices=[
                                ("host", _("Host's contact groups have precedence")),
                                ("rule", _("Contact groups in rule have precedence")),
                            ],
                            help=_(
                                "Here, you can specify which contact groups shall have "
                                "precedence when both, the host of an event can be found in the "
                                "monitoring and the event rule has defined contact groups for the event."
                            ),
                            default_value="host",
                        ),
                    ),
                ],
                help=_(
                    "When you expect this rule to receive events from hosts that are <i>not</i> "
                    "known to the monitoring, you can specify contact groups for controlling "
                    "the visibility and eventually triggered notifications here.<br>"
                    "<br><i>Notes:</i><br>"
                    "1. If you activate this option and do not specify any group, then "
                    "users with restricted permissions can never see these events.<br>"
                    "2. If both the host is found in the monitoring <b>and</b> contact groups are "
                    "specified in the rule then usually the host's contact groups have precedence. "
                ),
                optional_keys=[],
            ),
        ),
        (
            "actions",
            ListChoice(
                title=_("Actions"),
                help=_("Actions to automatically perform when this event occurs"),
                choices=action_choices,
            ),
        ),
        (
            "actions_in_downtime",
            DropdownChoice(
                title=_("Do actions"),
                choices=[
                    (True, _("even when the host is in downtime")),
                    (False, _("only when the host is not in downtime")),
                ],
                default_value=True,
                help=_(
                    "With this setting you can prevent actions to be executed when "
                    "the host is in downtime. This setting applies to events that are "
                    "related to an existing monitoring host. Other event actions will "
                    "always be executed."
                ),
            ),
        ),
        (
            "cancel_actions",
            ListChoice(
                title=_("Actions when cancelling"),
                help=_("Actions to automatically perform when an event is being cancelled."),
                choices=action_choices,
            ),
        ),
        (
            "cancel_action_phases",
            DropdownChoice(
                title=_("Do cancelling actions"),
                choices=[
                    ("always", _("Always when an event is being cancelled")),
                    ("open", _("Only when the cancelled event is in phase OPEN")),
                ],
                help=_(
                    "With this setting you can prevent actions to be executed when "
                    "events are being cancelled that are in the phases DELAYED or COUNTING."
                ),
            ),
        ),
        (
            "autodelete",
            Checkbox(
                title=_("Automatic deletion"),
                label=_("Delete event right after triggering its actions"),
                help=_(
                    "Incoming messages might trigger actions (when configured above), "
                    "afterwards only an entry in the event history will be left. There "
                    'will be no "open event" to be handled by the administrators.'
                ),
            ),
        ),
        (
            "event_limit",
            Alternative(
                title=_("Custom event limit"),
                help=_(
                    "Use this option to override the "
                    '<a href="event_console_settings.py?varname=event_limit">'
                    "global rule event limit</a>"
                ),
                elements=[
                    FixedValue(
                        value=None,
                        title=_("Use global rule limit"),
                        totext="",
                    ),
                    vs_ec_rule_limit(),
                ],
            ),
        ),
        (
            "count",
            Dictionary(
                title=_("Count messages in interval"),
                help=_(
                    "With this option, rules are not executed until "
                    "the matching message has been received for the count specified. "
                    "Counting activates the aggregation of messages matching this rule, "
                    "combining them into one event, even if <i>count</i> is "
                    "set to 1."
                ),
                optional_keys=False,
                columns=2,
                elements=[
                    (
                        "count",
                        Integer(
                            title=_("Count until triggered"),
                            help=_(
                                "That many times the message must occur until an event moves out of the <i>counting</i> state"
                            ),
                            minvalue=1,
                        ),
                    ),
                    (
                        "period",
                        Age(
                            title=_("Time period for counting"),
                            help=_(
                                "If an event is still in the <i>counting</i> state after the time period has passed, it will be removed from the Event Console. "
                                "Only events which reach or exceed their expected count within the time period are kept."
                            ),
                            default_value=86400,
                        ),
                    ),
                    (
                        "algorithm",
                        DropdownChoice(
                            title=_("Algorithm"),
                            help=_(
                                "Select how the count is computed. The algorithm <i>Interval</i> will count the "
                                "number of messages from the first occurrence and reset this counter as soon as "
                                "the interval is elapsed or the maximum count has reached. The token bucket algorithm "
                                "does not work with intervals but simply decreases the current count by one for "
                                "each partial time interval. Please refer to the online documentation for more details."
                            ),
                            choices=[
                                ("interval", _("Interval")),
                                ("tokenbucket", _("Token bucket")),
                                ("dynabucket", _("Dynamic token bucket")),
                            ],
                            default_value="interval",
                        ),
                    ),
                    (
                        "count_duration",
                        Optional(
                            valuespec=Age(
                                label=_("Count only for"),
                                help=_(
                                    "When the event is in the state <i>open</i> for that time span "
                                    "then no further messages of the same time will be added to the "
                                    "event. It will stay open, but the count does not increase anymore. "
                                    "Any further matching message will create a new event."
                                ),
                            ),
                            label=_("Discontinue counting after time has elapsed"),
                            none_label=_("Bar"),
                        ),
                    ),
                    (
                        "count_ack",
                        Checkbox(
                            label=_("Continue counting when event is <b>acknowledged</b>"),
                            help=_(
                                "Otherwise counting will start from one with a new event for "
                                "the next rule match."
                            ),
                            default_value=False,
                        ),
                    ),
                    (
                        "separate_host",
                        Checkbox(
                            label=_("Force separate events for different <b>hosts</b>"),
                            help=_(
                                "When aggregation is turned on and the rule matches for "
                                "two different hosts then these two events will be kept "
                                "separate if you check this box."
                            ),
                            default_value=True,
                        ),
                    ),
                    (
                        "separate_application",
                        Checkbox(
                            label=_("Force separate events for different <b>applications</b>"),
                            help=_(
                                "When aggregation is turned on and the rule matches for "
                                "two different applications then these two events will be kept "
                                "separate if you check this box."
                            ),
                            default_value=True,
                        ),
                    ),
                    (
                        "separate_match_groups",
                        Checkbox(
                            label=_("Force separate events for different <b>match groups</b>"),
                            help=_(
                                "When you use subgroups in the regular expression of your "
                                "match text then you can have different values for the matching "
                                "groups be reflected in different events."
                            ),
                            default_value=True,
                        ),
                    ),
                ],
            ),
        ),
        (
            "expect",
            Dictionary(
                title=_("Expect regular messages"),
                help=_(
                    "With this option activated you can make the Event Console monitor "
                    "that a certain number of messages are <b>at least</b> seen within "
                    "each regular time interval. Otherwise an event will be created. "
                    "The options <i>week</i>, <i>two days</i> and <i>day</i> refer to "
                    "periodic intervals aligned at 00:00:00 on the 1st of January 1970. "
                    "You can specify a relative offset in hours in order to re-align this "
                    "to any other point of time. In a distributed environment, make "
                    "sure to specify which site should expect the messages in the match "
                    "criteria above, else all sites with config replication will warn if "
                    "messages fail to arrive."
                ),
                optional_keys=False,
                columns=2,
                elements=[
                    (
                        "interval",
                        CascadingDropdown(
                            title=_("Interval"),
                            separator="&nbsp;",
                            choices=[
                                (
                                    7 * 86400,
                                    _("week"),
                                    Integer(
                                        label=_("Timezone offset"),
                                        unit=_("hours"),
                                        default_value=0,
                                        minvalue=-167,
                                        maxvalue=167,
                                    ),
                                ),
                                (
                                    2 * 86400,
                                    _("two days"),
                                    Integer(
                                        label=_("Timezone offset"),
                                        unit=_("hours"),
                                        default_value=0,
                                        minvalue=-47,
                                        maxvalue=47,
                                    ),
                                ),
                                (
                                    86400,
                                    _("day"),
                                    DropdownChoice(
                                        label=_("in timezone"),
                                        choices=[
                                            (-12, _("UTC -12 hours")),
                                            (-11, _("UTC -11 hours")),
                                            (-10, _("UTC -10 hours")),
                                            (-9, _("UTC -9 hours")),
                                            (-8, _("UTC -8 hours")),
                                            (-7, _("UTC -7 hours")),
                                            (-6, _("UTC -6 hours")),
                                            (-5, _("UTC -5 hours")),
                                            (-4, _("UTC -4 hours")),
                                            (-3, _("UTC -3 hours")),
                                            (-2, _("UTC -2 hours")),
                                            (-1, _("UTC -1 hour")),
                                            (0, _("UTC")),
                                            (1, _("UTC +1 hour")),
                                            (2, _("UTC +2 hours")),
                                            (3, _("UTC +3 hours")),
                                            (4, _("UTC +4 hours")),
                                            (5, _("UTC +5 hours")),
                                            (6, _("UTC +8 hours")),
                                            (7, _("UTC +7 hours")),
                                            (8, _("UTC +8 hours")),
                                            (9, _("UTC +9 hours")),
                                            (10, _("UTC +10 hours")),
                                            (11, _("UTC +11 hours")),
                                            (12, _("UTC +12 hours")),
                                        ],
                                        default_value=0,
                                    ),
                                ),
                                (3600, _("hour")),
                                (900, _("15 minutes")),
                                (300, _("5 minutes")),
                                (60, _("minute")),
                            ],
                            default_value=3600,
                        ),
                    ),
                    (
                        "count",
                        Integer(
                            title=_("Number of expected messages"),
                            minvalue=1,
                        ),
                    ),
                    (
                        "merge",
                        MigrateNotUpdated(
                            valuespec=CascadingDropdown(
                                title=_("Merge with open event"),
                                help=_(
                                    "If there already exists an open event because of absent "
                                    "messages according to this rule, you can optionally merge "
                                    "the new incident with the existing event or create a new "
                                    "event for each interval with absent messages."
                                ),
                                choices=[
                                    ("open", _("Merge if there is an open un-acknowledged event")),
                                    (
                                        "acked",
                                        _("Merge even if there is an acknowledged event"),
                                        Checkbox(
                                            title=_("Reset acknowledged state"),
                                            label=_(
                                                'Reset acknowledged events back to "open" on merge'
                                            ),
                                            help=_(
                                                "The state of the event is reset back to "
                                                '"open" in this case. This behavior is based on the '
                                                "assumption that you want to be informed when there is "
                                                "new information. However, there are also use cases where "
                                                "new incoming messages should be counted to the already "
                                                'existing event in the "ack" state and the "ack" '
                                                "state should be kept. To achieve this, the configuration "
                                                'option "Reset acknowledged state" can be disabled below.'
                                            ),
                                        ),
                                    ),
                                    (
                                        "never",
                                        _("Create a new event for each incident - never merge"),
                                    ),
                                ],
                                default_value="open",
                            ),
                            # The "ackend" sub option was introduced with 1.6.0p20
                            migrate=lambda v: ("acked", True) if v == "acked" else v,
                        ),
                    ),
                ],
            ),
        ),
        (
            "delay",
            Age(
                title=_("Delay event creation"),
                help=_(
                    "The creation of an event will be delayed by this time period. This "
                    "does only make sense for events that can be cancelled by a negative "
                    "rule."
                ),
            ),
        ),
        (
            "livetime",
            Tuple(
                title=_("Limit event lifetime"),
                help=_(
                    "If you set a lifetime of an event, then it will automatically be "
                    "deleted after that time if, even if no action has taken by the user. You can "
                    "decide whether to expire open, acknowledged or both types of events. The lifetime "
                    "always starts when the event is entering the open state."
                ),
                elements=[
                    Age(),
                    ListChoice(
                        choices=[
                            ("open", _("Expire events that are in the state <i>open</i>")),
                            ("ack", _("Expire events that are in the state <i>acknowledged</i>")),
                        ],
                        default_value=["open"],
                    ),
                ],
            ),
        ),
        (
            "match",
            RegExp(
                title=_("Text to match"),
                help=_(
                    "The rule only applies when the given regular expression matches "
                    "the message text (infix search)."
                ),
                size=64,
                mode=RegExp.infix,
                case_sensitive=False,
            ),
        ),
        (
            "match_site",
            DualListChoice(
                title=_("Match site"),
                help=_("Apply this rule only on the following sites"),
                choices=get_event_console_site_choices(),
                locked_choices=list(
                    enabled_sites(site_configs).keys()
                    - dict(get_event_console_site_choices()).keys()
                ),
                # astrein: disable=localization-named-placeholder
                locked_choices_text_singular=_("%d locked site"),
                # astrein: disable=localization-named-placeholder
                locked_choices_text_plural=_("%d locked sites"),
            ),
        ),
        (
            "match_host",
            RegExp(
                title=_("Match host"),
                help=_(
                    "The rule only applies when the given regular expression matches "
                    "the host name the message originates from. Note: in some cases the "
                    "event might use the IP address instead of the host name."
                ),
                mode=RegExp.complete,
                case_sensitive=False,
            ),
        ),
        (
            "match_ipaddress",
            IPNetwork(
                ip_class=None,
                title=_("Match original source IP address or network"),
                help=_(
                    "The rule only applies when the event is being received from a "
                    "certain IP address. You can specify either a single IP address "
                    "or an IPv4/IPv6 network in the notation X.X.X.X/Bits or X:X:.../Bits for IPv6"
                ),
            ),
        ),
        (
            "match_application",
            RegExp(
                title=_("Match syslog application (tag)"),
                help=_("Regular expression for matching the syslog tag (case insensitive)"),
                size=64,
                mode=RegExp.infix,
                case_sensitive=False,
            ),
        ),
        (
            "match_priority",
            Tuple(
                title=_("Match syslog priority"),
                help=_("Define a range of syslog priorities this rule matches"),
                orientation="horizontal",
                show_titles=False,
                elements=[
                    DropdownChoice(
                        label=_("from:"),
                        choices=syslog_priorities,
                        default_value=4,
                    ),
                    DropdownChoice(
                        label=_(" to:"),
                        choices=syslog_priorities,
                        default_value=0,
                    ),
                ],
            ),
        ),
        (
            "match_facility",
            DropdownChoice(
                title=_("Match syslog facility"),
                help=_(
                    "Make the rule match only if the message has a certain syslog facility. "
                    "Messages not having a facility are classified as <tt>user</tt>."
                ),
                choices=syslog_facilities,
            ),
        ),
        (
            "match_sl",
            Tuple(
                title=_("Match service level"),
                help=_(
                    "This setting is only useful if you've configured service levels for hosts. "
                    "If the event results from forwarded service notifications or logwatch "
                    "messages the service's configured service level is used here. In such cases "
                    "you can make this rule match only certain service levels."
                ),
                orientation="horizontal",
                show_titles=False,
                elements=[
                    DropdownChoice(
                        label=_("from:"),
                        choices=service_levels,
                        prefix_values=True,
                    ),
                    DropdownChoice(
                        label=_(" to:"),
                        choices=service_levels,
                        prefix_values=True,
                    ),
                ],
            ),
        ),
        (
            "match_timeperiod",
            watolib.timeperiods.TimeperiodSelection(
                title=_("Match only during time period"),
                help=_(
                    "Match this rule only during times where the selected time period from the monitoring "
                    "system is active. The Time Period definitions are taken from the monitoring core that "
                    "is running on the same host or OMD site as the event daemon. Please note, that this "
                    "selection only offers time periods that are defined with Setup."
                ),
            ),
        ),
        (
            "match_ok",
            RegExp(
                title=_("Text to cancel event(s)"),
                help=_(
                    "If a matching message appears with this text, then events created "
                    "by this rule will automatically be cancelled if host, application and match groups match. "
                    'If this expression has fewer match groups than "Text to match", '
                    "it will cancel all events where the specified groups match the same number "
                    "of groups in the initial text, starting from the left."
                ),
                size=64,
                mode=RegExp.infix,
                case_sensitive=False,
            ),
        ),
        (
            "cancel_priority",
            Tuple(
                title=_("Syslog priority to cancel event"),
                help=_(
                    "If the priority of the event lies within this range and either no text to cancel "
                    "is specified or that text also matched, then events created with this rule will "
                    "automatically be cancelled (if host, application, facility and match groups match)."
                ),
                orientation="horizontal",
                show_titles=False,
                elements=[
                    DropdownChoice(
                        label=_("from:"),
                        choices=syslog_priorities,
                        default_value=7,
                    ),
                    DropdownChoice(
                        label=_(" to:"),
                        choices=syslog_priorities,
                        default_value=5,
                    ),
                ],
            ),
        ),
        (
            "cancel_application",
            RegExp(
                title=_("Syslog application to cancel event"),
                help=_(
                    "If the application of the message matches this regular expression "
                    "(case insensitive) and either no text to cancel is specified or "
                    "that text also matched, then events created by this rule will "
                    "automatically be cancelled (if host, facility and match groups match)."
                ),
                mode=RegExp.infix,
                case_sensitive=False,
            ),
        ),
        (
            "invert_matching",
            Checkbox(
                title=_("Invert matching"),
                label=_(
                    "Negate match: Execute this rule if the upper conditions are <b>not</b> fulfilled."
                ),
                help=_(
                    "By activating this checkbox, the complete combined rule conditions will be inverted. That means that this rule will be executed, if at least one of the conditions does <b>not</b> match. This can e.g. be used for skipping a rule pack if the message text does not contain <tt>ORA-</tt>. Please note: When an inverted rule matches there can never be match groups."
                ),
            ),
        ),
        (
            "set_text",
            TextInput(
                title=_("Rewrite message text"),
                help=_(
                    "Replace the message text with this text. If you have bracketed "
                    "groups in the text to match, then you can use the placeholders "
                    "<tt>\\1</tt>, <tt>\\2</tt>, etc. for inserting the first, second "
                    "etc matching group."
                )
                + _(
                    "The placeholder <tt>\\0</tt> will be replaced by the original text of this field. "
                    "This allows you to add new information at the beginning or at the end. "
                )
                + _(
                    "You can also use the placeholders $MATCH_GROUPS_MESSAGE_1$ for message match groups and "
                    "$MATCH_GROUPS_SYSLOG_APPLICATION_1$</tt> for the syslog application match groups."
                ),
                size=64,
                allow_empty=False,
            ),
        ),
        (
            "set_host",
            TextInput(
                title=_("Rewrite host name"),
                help=_(
                    "Replace the host name with this text. If you have bracketed "
                    "groups in the text to match, then you can use the placeholders "
                    "<tt>\\1</tt>, <tt>\\2</tt>, etc. for inserting the first, second "
                    "etc matching group."
                )
                + _(
                    "The placeholder <tt>\0</tt> will be replaced by the original text of this field "
                    "to match. Note that as an alternative, you may also use the rule "
                    "<tt>Host name translation</tt> for incoming messages in the global settings "
                    "of the EC to accomplish your task."
                )
                + _(
                    "You can also use the placeholders $MATCH_GROUPS_MESSAGE_1$ for message match groups and "
                    "$MATCH_GROUPS_SYSLOG_APPLICATION_1$</tt> for the syslog application match groups."
                ),
                allow_empty=False,
            ),
        ),
        (
            "set_application",
            TextInput(
                title=_("Rewrite application"),
                help=_(
                    "Replace the application (syslog tag) with this text. If you have bracketed "
                    "groups in the text to match, then you can use the placeholders "
                    "<tt>\\1</tt>, <tt>\\2</tt>, etc. for inserting the first, second "
                    "etc matching group."
                )
                + _(
                    "The placeholder <tt>\\0</tt> will be replaced by the original text of this field. "
                    "This allows you to add new information at the beginning or at the end."
                )
                + _(
                    "You can also use the placeholders $MATCH_GROUPS_MESSAGE_1$ for message match groups and "
                    "$MATCH_GROUPS_SYSLOG_APPLICATION_1$</tt> for the syslog application match groups."
                ),
                allow_empty=False,
            ),
        ),
        (
            "set_comment",
            TextInput(
                title=_("Add comment"),
                help=_(
                    "Attach a comment to the event. If you have bracketed "
                    "groups in the text to match, then you can use the placeholders "
                    "<tt>\\1</tt>, <tt>\\2</tt>, etc. for inserting the first, second "
                    "etc. matching group."
                )
                + _(
                    "The placeholder <tt>\\0</tt> will be replaced by the original message text. "
                    "This allows you to add new information at the beginning or at the end."
                ),
                size=64,
                allow_empty=False,
            ),
        ),
        (
            "set_contact",
            TextInput(
                title=_("Add contact information"),
                help=_(
                    "Attach information about a contact person. If you have bracketed "
                    "groups in the text to match, then you can use the placeholders "
                    "<tt>\\1</tt>, <tt>\\2</tt>, etc. for inserting the first, second "
                    "etc. matching group."
                )
                + _(
                    "The placeholder <tt>\\0</tt> will be replaced by the original text of this field. "
                    "This allows you to add new information at the beginning or at the end."
                ),
                size=64,
                allow_empty=False,
            ),
        ),
    ]

    return Dictionary(
        title=_("Rule Properties"),
        elements=elements,
        optional_keys=[
            "delay",
            "livetime",
            "count",
            "expect",
            "match_priority",
            "match_priority",
            "match_facility",
            "match_sl",
            "match_host",
            "match_site",
            "match_ipaddress",
            "match_application",
            "match_timeperiod",
            "set_text",
            "set_host",
            "set_application",
            "set_comment",
            "set_contact",
            "cancel_priority",
            "cancel_application",
            "match_ok",
            "contact_groups",
        ],
        headers=[
            (
                _("Rule Properties"),
                ["id", "description", "comment", "docu_url", "disabled", "customer"],
            ),
            (
                _("Matching Criteria"),
                [
                    "match",
                    "match_site",
                    "match_host",
                    "match_ipaddress",
                    "match_application",
                    "match_priority",
                    "match_facility",
                    "match_sl",
                    "match_ok",
                    "cancel_priority",
                    "cancel_application",
                    "match_timeperiod",
                    "invert_matching",
                ],
            ),
            (
                _("Outcome & Action"),
                [
                    "state",
                    "sl",
                    "contact_groups",
                    "actions",
                    "actions_in_downtime",
                    "cancel_actions",
                    "cancel_action_phases",
                    "drop",
                    "autodelete",
                    "event_limit",
                ],
            ),
            (_("Counting & timing"), ["count", "expect", "delay", "livetime"]),
            (
                _("Rewriting"),
                ["set_text", "set_host", "set_application", "set_comment", "set_contact"],
            ),
        ],
        render="form",
        form_narrow=True,
    )


class SampleConfigGeneratorECSampleRulepack(SampleConfigGenerator):
    @classmethod
    @override
    def ident(cls) -> str:
        return "ec_sample_rule_pack"

    @classmethod
    @override
    def sort_index(cls) -> int:
        return 50

    @override
    def generate(self, tree: FolderTree) -> None:
        ec.save_rule_packs(
            [ec.default_rule_pack([])],
            pretty_print=True,
            path=ec.create_paths(cmk.utils.paths.omd_root).rule_pack_dir.value,
        )


# .
#   .--Setup---------------------------------------------------------------.
#   |                     ____       _                                     |
#   |                    / ___|  ___| |_ _   _ _ __                        |
#   |                    \___ \ / _ \ __| | | | '_ \                       |
#   |                     ___) |  __/ |_| |_| | |_) |                      |
#   |                    |____/ \___|\__|\__,_| .__/                       |
#   |                                         |_|                          |
#   +----------------------------------------------------------------------+
#   |                                                                      |
#   '----------------------------------------------------------------------'


class ABCEventConsoleMode(WatoMode, abc.ABC):
    def __init__(self, edition: Edition, ctx: PageContext) -> None:
        config_domain = config_domain_registry[EVENT_CONSOLE]
        assert isinstance(config_domain, ConfigDomainEventConsole)
        self._config_domain = config_domain
        self._paths = ec.create_paths(cmk.utils.paths.omd_root)
        super().__init__(edition, ctx)

    @functools.cached_property
    def _rule_packs(self) -> list[ec.ECRulePack]:
        """The rule packs, loaded only by the modes using them, e.g. not by the MIB pages

        The modes of a request share them, see _load_rule_packs()."""
        return _load_rule_packs(self._paths, self._edition)

    def _mib_dirs(self) -> Sequence[tuple[Path, str, bool]]:
        # ASN1 MIB source directory candidates. Non existing dirs are ok.
        return [
            (self._paths.local_mibs_dir.value, _("Custom MIBs"), True),
            (self._paths.checkmk_mibs_dir.value, _("MIBs shipped with Checkmk"), False),
            (self._paths.system_mibs_dir.value, _("System MIBs"), False),
        ]

    def _save_rules(self, config: Config) -> None:
        ec.save_rule_packs(
            self._rule_packs,
            pretty_print=config.mkeventd_pprint_rules,
            path=self._paths.rule_pack_dir.value,
        )

    def _export_mkp_rule_pack(self, rule_pack: ec.ECRulePack, config: Config) -> None:
        ec.export_rule_pack(
            rule_pack,
            pretty_print=config.mkeventd_pprint_rules,
            path=self._paths.mkp_rule_pack_dir.value,
        )

    def _verify_ec_enabled(self, *, enabled: bool) -> None:
        if not enabled:
            raise MKUserError(None, _('The Event Console is disabled ("omd config").'))

    def _search_expression(self) -> str | None:
        return get_search_expression()

    def _rule_pack_ids(self) -> list[str]:
        return [rule_pack["id"] for rule_pack in self._rule_packs]

    def _requested_rule_pack(self) -> tuple[int, ec.ECRulePack, RulePackRef]:
        """Returns the position, the rule pack and the reference to it the request tells"""
        nr = self._requested_rule_pack_position("rule_pack")
        return nr, self._rule_packs[nr], RulePackRef.of(self._rule_packs)[nr]

    def _requested_rule_pack_position(self, varname: str) -> int:
        """The position of the rule pack the variables of RulePackRef.to_vars() tell"""
        return RulePackRef.existing_position(
            self._rule_pack_ids(), varname, _("The requested rule pack does not exist.")
        )

    def _writable_rule_pack(self, nr: int, type_: ec.RulePackType) -> ec.ECRulePack:
        """The rule pack at the position, for changing it

        An unmodified rule pack of an MKP is replaced by a copy, so the changes go into a modified
        rule pack instead of the MKP."""
        if type_ == ec.RulePackType.unmodified_mkp:
            ec.override_rule_pack_proxy(nr, self._rule_packs)
        return self._rule_packs[nr]

    def _event_from_html_vars(self, varprefix: str) -> ec.Event:
        vs = self._vs_mkeventd_event()
        value = vs.from_html_vars(varprefix)
        vs.validate_value(value, varprefix)
        # cast needed because ValueSpecs don't obey "Parse, don't validate!"
        return cast(ec.Event, value)

    def _show_event_simulator(self) -> ec.Event | None:
        event = user.load_file("simulated_event", {})
        with html.form_context("simulator"):
            self._vs_mkeventd_event().render_input("event", event)
            forms.end()
            html.hidden_fields()
            html.button("_simulate", _("Try out"))
            html.button("_generate", _("Generate event"))
        html.br()

        return (
            self._event_from_html_vars("event")
            if request.var("_simulate") or request.var("_generate")
            else None
        )

    def _event_simulation_action(self) -> bool:
        if not request.var("_simulate") and not request.var("_generate"):
            return False

        event = self._event_from_html_vars("event")
        user.save_file("simulated_event", event)

        if request.var("_simulate"):
            return True

        if not event.get("application"):
            raise MKUserError("event_p_application", _("Please specify an application name"))
        if not event.get("host"):
            raise MKUserError("event_p_host", _("Please specify a host name"))
        rfc = send_event(event)
        flash(
            HTML.with_escaping(_("Test event generated and sent to Event Console."))
            + HTMLWriter.render_br()
            + HTMLWriter.render_pre(rfc)
        )
        return True

    def _add_change(
        self,
        action_name: str,
        text: str,
        *,
        domains: Iterable[ABCConfigDomain] | None = None,
        pending_changes: PendingChanges,
    ) -> None:
        pending_changes.add(
            Change(
                action_name=action_name,
                text=text,
                domains=[d.ident() for d in (domains or [self._config_domain])],
            ),
            ChangeScope.sites(_get_event_console_sync_sites()),
        )

    def _vs_mkeventd_event(self) -> Dictionary:
        """Valuespec for simulating an event"""
        return Dictionary(
            title=_("Event simulator"),
            help=_("You can simulate an event here and check out which rules are matching."),
            render="form",
            form_narrow=True,
            optional_keys=False,
            elements=[
                (
                    "text",
                    TextInput(
                        title=_("Message text"),
                        size=30,
                        try_max_width=True,
                        allow_empty=False,
                        default_value=_("Still nothing happened."),
                    ),
                ),
                (
                    "application",
                    TextInput(
                        title=_("Application name"),
                        help=_("The syslog tag"),
                        size=40,
                        default_value=_("Foobar-Daemon"),
                        allow_empty=True,
                    ),
                ),
                (
                    "host",
                    TextInput(
                        title=_("Host lookup element"),
                        help=_("Host name, IP address or host alias the event is relevant for"),
                        size=40,
                        default_value=_("myhost089"),
                        allow_empty=True,
                        regex="^\\S*$",
                        regex_error=_("The host name may not contain spaces."),
                    ),
                ),
                (
                    "ipaddress",
                    IPAddress(
                        ip_class=None,
                        title=_("Event source IPv4/IPv6 address"),
                        help=_("Original IP address the event was received from"),
                        default_value="1.2.3.4",
                    ),
                ),
                (
                    "priority",
                    DropdownChoice(
                        title=_("Syslog priority"),
                        choices=syslog_priorities,
                        default_value=5,
                    ),
                ),
                (
                    "facility",
                    DropdownChoice(
                        title=_("Syslog facility"),
                        choices=syslog_facilities,
                        default_value=1,
                    ),
                ),
                (
                    "sl",
                    DropdownChoice(
                        title=_("Service level"),
                        choices=service_levels,
                        prefix_values=True,
                    ),
                ),
                (
                    "site",
                    DropdownChoice(
                        title=_("Simulate for site"),
                        choices=get_event_console_site_choices,
                    ),
                ),
            ],
        )


def _get_rule_stats_from_ec() -> Mapping[str, int]:
    # Add information about rule hits: If we are running on OMD then we know
    # the path to the state retention file of mkeventd and can read the rule
    # statistics directly from that file.
    rule_stats: dict[str, int] = {}
    for rule_id, count in sites.live().query("GET eventconsolerules\nColumns: rule_id rule_hits\n"):
        rule_stats.setdefault(rule_id, 0)
        rule_stats[rule_id] += count
    return rule_stats


class ModeEventConsoleRulePacks(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_rule_packs"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.edit"]

    @override
    def title(self) -> str:
        return _("Event Console rule packs")

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        menu = PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="rule_packs",
                    title=_("Rule packs"),
                    topics=list(self._page_menu_topics_rules()),
                ),
                PageMenuDropdown(
                    name="event_console",
                    title=_("Event Console"),
                    topics=list(self._page_menu_topics_mkeventd()),
                ),
            ],
            breadcrumb=breadcrumb,
            inpage_search=PageMenuSearch(),
        )
        menu.add_doc_reference(_("The Event Console"), DocReference.EVENTCONSOLE)

        return menu

    def _page_menu_topics_rules(self) -> Iterator[PageMenuTopic]:
        if not user.may("mkeventd.edit"):
            return

        yield PageMenuTopic(
            title=_("Add rule pack"),
            entries=[
                PageMenuEntry(
                    title=_("Add rule pack"),
                    icon_name=StaticIcon(IconNames.new),
                    item=make_simple_link(
                        makeuri_contextless(
                            request,
                            [
                                ("mode", "mkeventd_edit_rule_pack"),
                            ],
                        )
                    ),
                    is_shortcut=True,
                    is_suggested=True,
                ),
            ],
        )

    def _page_menu_topics_mkeventd(self) -> Iterator[PageMenuTopic]:
        if not user.may("mkeventd.edit"):
            return

        yield PageMenuTopic(
            title=_("Local Event Console"),
            entries=[
                PageMenuEntry(
                    title=_("Reset counters"),
                    icon_name=StaticIcon(IconNames.reload_cmk),
                    item=make_simple_link(
                        make_confirm_delete_link(
                            i18n=_,
                            url=makeactionuri_contextless(
                                request,
                                transactions.get(),
                                [("mode", "mkeventd_rule_packs"), ("_reset_counters", "1")],
                                filename="wato.py",
                            ),
                            title=_("Reset all rule hit counters to zero"),
                            message=_("This affects all rule packs."),
                            confirm_button=_("Reset"),
                        )
                    ),
                ),
                _page_menu_entry_status(),
            ],
        )

        yield PageMenuTopic(
            title=_("Setup"),
            entries=[
                _page_menu_entry_settings(is_suggested=True),
                _page_menu_entry_rulesets(),
                _page_menu_entry_snmp_mibs(),
            ],
        )

    @override
    def action(self, config: Config) -> ActionResult:
        if not transactions.check_transaction(request):
            return redirect(self.mode_url())

        if self._event_simulation_action():
            return None

        pending_changes = _pending_changes_for_ec(config=config, acting_user=user.id)

        # Deletion of rule packs
        if request.has_var("_delete"):
            nr, rule_pack = self._rule_pack_to_change("_delete")
            self._add_change(
                action_name="delete-rule-pack",
                text=_("Deleted rule pack %(rule_pack_id)s") % {"rule_pack_id": rule_pack["id"]},
                pending_changes=pending_changes,
            )
            del self._rule_packs[nr]
            self._save_rules(config)

        # Reset all rule hit counters
        elif request.has_var("_reset_counters"):
            if _reset_rule_hit_counters():
                self._add_change(
                    action_name="counter-reset",
                    text=_("Reset all rule hit counters to zero"),
                    pending_changes=pending_changes,
                )

        # Copy rules from master
        elif request.has_var("_copy_rules"):
            self._copy_rules_from_master(
                connect_timeout=config.mkeventd_connect_timeout,
                pretty_print=config.mkeventd_pprint_rules,
            )
            self._add_change(
                action_name="copy-rules-from-master",
                text=_("Copied the event rules from the central site into the local configuration"),
                pending_changes=pending_changes,
            )
            flash(_("Copied rules from central site"))

        # Move rule packs, which the list offers for every one unless searching
        elif request.has_var("_move"):
            from_pos = self._requested_rule_pack_position("_move")
            _verify_order(
                self._rule_pack_ids(),
                _("The rule packs changed meanwhile, so please move the rule pack again."),
            )
            rule_pack = self._rule_packs[from_pos]
            to_pos = request.get_integer_input_mandatory("_index")
            if not 0 <= to_pos < len(self._rule_packs):
                raise MKUserError(
                    "_index",
                    _("There is no position %(nr)d to move the rule pack to.") % {"nr": to_pos},
                )
            del self._rule_packs[from_pos]  # make to_pos now match!
            self._rule_packs[to_pos:to_pos] = [rule_pack]
            self._save_rules(config)
            self._add_change(
                action_name="move-rule-pack",
                text=_("Changed position of rule pack %(rule_pack_id)s")
                % {"rule_pack_id": rule_pack["id"]},
                pending_changes=pending_changes,
            )

        # Export rule pack
        elif request.has_var("_export"):
            nr, rule_pack = self._rule_pack_to_change("_export")
            self._export_mkp_rule_pack(rule_pack, config)
            self._rule_packs[nr] = ec.MkpRulePackProxy(rule_pack["id"])
            self._save_rules(config)
            self._add_change(
                action_name="export-rule-pack",
                text=_("Made rule pack %(rule_pack_id)s available for MKP export")
                % {"rule_pack_id": rule_pack["id"]},
                pending_changes=pending_changes,
            )

        # Make rule pack non-exportable
        elif request.has_var("_dissolve"):
            nr, rule_pack = self._rule_pack_to_change("_dissolve")
            assert isinstance(rule_pack, ec.MkpRulePackProxy)
            self._rule_packs[nr] = rule_pack.get_rule_pack_spec()
            self._save_rules(config)
            ec.remove_exported_rule_pack(self._rule_packs[nr], self._paths.mkp_rule_pack_dir.value)
            self._add_change(
                action_name="dissolve-rule-pack",
                text=_("Removed rule_pack %(rule_pack_id)s from MKP export")
                % {"rule_pack_id": rule_pack["id"]},
                pending_changes=pending_changes,
            )

        # Reset to rule pack provided via MKP
        elif request.has_var("_reset"):
            nr, rule_pack = self._rule_pack_to_change("_reset")
            self._rule_packs[nr] = ec.MkpRulePackProxy(rule_pack["id"])
            self._save_rules(config)
            self._add_change(
                action_name="reset-rule-pack",
                text=_("Reset the rules of rule pack %(id_)s to the ones provided via MKP")
                % {"id_": rule_pack["id"]},
                pending_changes=pending_changes,
            )

        # Synchronize modified rule pack with MKP
        elif request.has_var("_synchronize"):
            nr, rule_pack = self._rule_pack_to_change("_synchronize")
            self._export_mkp_rule_pack(rule_pack, config)
            self._rule_packs[nr] = ec.MkpRulePackProxy(rule_pack["id"])
            self._save_rules(config)
            self._add_change(
                action_name="synchronize-rule-pack",
                text=_("Synchronized MKP with the modified rule pack %(id_)s")
                % {"id_": rule_pack["id"]},
                pending_changes=pending_changes,
            )

        return redirect(self.mode_url())

    def _offers(self, action: str, rule_pack_type: ec.RulePackType, *, unique_id: bool) -> bool:
        """Whether the list offers the action for a rule pack of the type

        The list offers moving every rule pack, so this doesn't tell it. The export of a rule pack is
        the file named after its ID, which the export of another rule pack with the ID would replace,
        so the list offers exporting only one whose ID is unique."""
        # Only the commercial editions have MKPs.
        mkps = self._edition is not Edition.COMMUNITY
        match action:
            case "_delete":
                return rule_pack_type is ec.RulePackType.internal
            case "_export":
                return mkps and rule_pack_type is ec.RulePackType.internal and unique_id
            case "_dissolve":
                return mkps and rule_pack_type is ec.RulePackType.exported
            case "_reset" | "_synchronize":
                return mkps and rule_pack_type is ec.RulePackType.modified_mkp
            case _:
                raise ValueError(action)

    def _unique_ids(self) -> set[str]:
        """The IDs only one rule pack has"""
        return {id_ for id_, count in Counter(self._rule_pack_ids()).items() if count == 1}

    def _rule_pack_to_change(self, varname: str) -> tuple[int, ec.ECRulePack]:
        """Returns the position and the rule pack with the ID of the variable

        The list must still offer the action for the rule pack."""
        nr = self._requested_rule_pack_position(varname)
        rule_pack = self._rule_packs[nr]
        if not self._offers(
            varname,
            ec.RulePackType.type_of(rule_pack, _rule_pack_to_mkp_map(self._paths, self._edition)),
            unique_id=rule_pack["id"] in self._unique_ids(),
        ):
            raise MKUserError(
                varname,
                _("This is not possible for the rule pack %(rule_pack_id)s in its current state.")
                % {"rule_pack_id": rule_pack["id"]},
            )
        return nr, rule_pack

    def _copy_rules_from_master(self, *, connect_timeout: int, pretty_print: bool) -> None:
        answer = query_ec_directly(b"REPLICATE 0", connect_timeout)
        if "rules" not in answer:
            raise MKGeneralException(_("Cannot get rules from local event daemon."))
        ec.save_rule_packs(
            answer["rules"], pretty_print=pretty_print, path=self._paths.rule_pack_dir.value
        )

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        rep_mode = replication_mode()
        if rep_mode in ["sync", "takeover"]:
            copy_url = make_confirm_delete_link(
                i18n=_,
                url=makeactionuri_contextless(
                    request,
                    transactions.get(),
                    [("mode", "mkeventd_rule_packs"), ("_copy_rules", "1")],
                    filename="wato.py",
                ),
                title=_("Copy all event rules from the central site"),
                message=_("This will replace your local configuration"),
                confirm_button=_("Copy"),
            )
            html.show_warning(
                _(
                    "Warning: This Event Console is currently running as a remote replication"
                    ". The rules edited here will not be used. Instead a copy of the rules of the "
                    "central site are being used in the case of a takeover. The same holds for the event "
                    "actions in the global settings."
                )
                + html.render_br()
                + html.render_br()
                + _(
                    "If you want, you can copy the rule set of the central site into your local configuration: "
                )
                + html.render_icon_button(
                    copy_url, _("Copy rules from central site"), StaticIcon(IconNames.clone)
                )
            )

        elif rep_mode == "stopped":
            html.show_error(_("The Event Console is currently not running."))

        search_expression = self._search_expression()
        if search_expression:
            found_packs = self._filter_mkeventd_rule_packs(search_expression, self._rule_packs)
            title = _("Found rule packs")
        else:
            found_packs = {}
            title = _("Rule packs")

        # Simulator
        event = self._show_event_simulator()
        if not self._rule_packs:
            html.show_message(
                _(
                    "You have not created any rule packs yet. The Event Console is useless unless "
                    "you have activated <i>Force message archiving</i> in the global settings."
                )
            )

        id_to_mkp = _rule_pack_to_mkp_map(self._paths, self._edition)

        simulator = EventSimulator.for_event(event, config.sites, self._edition) if event else None
        have_match = False

        rule_stats = _get_rule_stats_from_ec()
        rule_pack_hits = [
            sum(rule_stats.get(rule["id"], 0) for rule in rule_pack["rules"])
            for rule_pack in self._rule_packs
        ]

        unique_ids = self._unique_ids()
        order = _order_digest(self._rule_pack_ids())
        with table_element(css="ruleset", limit=0, title=title) as table:
            for nr, (rule_pack, pack_ref) in enumerate(
                zip(self._rule_packs, RulePackRef.of(self._rule_packs), strict=True)
            ):
                id_ = rule_pack["id"]
                type_ = ec.RulePackType.type_of(rule_pack, id_to_mkp)
                unique_id = id_ in unique_ids

                # The table searching the HTML of the cells might miss found ones, e.g. ones found by
                # one of their rules, or with text the page escapes, so they stay fixed.
                found = nr in found_packs
                table.row(css=["matches_search"] if found else [], fixed=found)
                table.cell("#", css=["narrow nowrap"])
                html.write_text_permissive(nr)
                table.cell(_("Actions"), css=["buttons"])

                edit_url = makeuri_contextless(request, rule_pack_editor_vars(pack_ref))
                html.icon_button(
                    edit_url, _("Edit properties of this rule pack"), StaticIcon(IconNames.edit)
                )

                # Cloning does not work until we have unique IDs
                # clone_url  = makeuri_contextless(request, [("mode", "mkeventd_edit_rule_pack"), ("clone", nr)])
                # html.icon_button(clone_url, _("Create a copy of this rule pack"), "clone")

                table.element_dragger_url(
                    "tr", base_url=_rule_pack_action_url("_move", pack_ref, ("_order", order))
                )

                if self._offers("_delete", type_, unique_id=unique_id):
                    delete_url = make_confirm_delete_link(
                        i18n=_,
                        url=_rule_pack_action_url("_delete", pack_ref),
                        title=_("Delete rule pack #%(nr)d") % {"nr": nr},
                        suffix=rule_pack["title"],
                        message=_("ID: %(id_)s") % {"id_": id_}
                        + "<br>"
                        + _("Used rules: %(count)d") % {"count": len(rule_pack["rules"])},
                    )
                    html.icon_button(
                        delete_url, _("Delete this rule pack"), StaticIcon(IconNames.delete)
                    )
                else:
                    html.disabled_icon_button(
                        StaticIcon(IconNames.trans)
                    )  # Invisible dummy button for icon spacing

                rules_url = _rules_url(pack_ref, search_expression if found_packs.get(nr) else None)
                html.icon_button(
                    rules_url, _("Edit the rules in this pack"), StaticIcon(IconNames.rules)
                )

                for action, action_title, emblem in (
                    (
                        "_export",
                        _("Make this rule pack available in the Extension Packages module"),
                        "add",
                    ),
                    (
                        "_dissolve",
                        _("Remove this rule pack from the Extension Packages module"),
                        "disable",
                    ),
                    ("_reset", _("Reset rule pack to the MKP version"), "disable"),
                    ("_synchronize", _("Synchronize MKP with modified version"), "refresh"),
                ):
                    if self._offers(action, type_, unique_id=unique_id):
                        html.icon_button(
                            _rule_pack_action_url(action, pack_ref),
                            action_title,
                            StaticIcon(IconNames.mkps, emblem=emblem),
                        )

                if self._edition is not Edition.COMMUNITY:
                    table.cell(_("State"), css=["buttons"])
                    if type_ == ec.RulePackType.exported:
                        html.static_icon(
                            StaticIcon(IconNames.mkps),
                            title=_(
                                "This rule pack can be packaged with the Extension Packages module."
                            ),
                        )
                    elif type_ == ec.RulePackType.unmodified_mkp:
                        html.static_icon(
                            StaticIcon(IconNames.mkps),
                            title=_("This rule pack is provided via the MKP %(mkp)s.")
                            % {"mkp": id_to_mkp[id_]},
                        )
                    elif type_ == ec.RulePackType.modified_mkp:
                        html.static_icon(
                            StaticIcon(
                                IconNames.mkps,
                                emblem="warning",
                            ),
                            title=_(
                                "This rule pack is modified. Originally it was provided via the MKP %(mkp)s."
                            )
                            % {"mkp": id_to_mkp[id_]},
                        )

                if ec.rule_pack_disabled(rule_pack):
                    html.static_icon(
                        StaticIcon(IconNames.disabled),
                        title=_(
                            "This rule pack is currently disabled. None of its rules will be applied."
                        ),
                    )

                # Simulation of all rules in this pack
                elif simulator:
                    pack_match = simulator.match_rule_pack(rule_pack)
                    if (first_match := pack_match.first_match) is None:
                        msg = _("None of the rules in this pack matches")
                        icon = StaticIcon(IconNames.hyphen)
                    else:
                        msg = _("Number of matching rules in this pack: %(matches)d") % {
                            "matches": pack_match.matching_rules
                        }
                        if first_match.outcome is ec.MatchOutcome.SKIP_PACK:
                            msg += _(", the first match skips this rule pack")
                            icon = StaticIcon(IconNames.hyphen)
                        else:
                            if first_match.outcome is ec.MatchOutcome.CANCEL_EVENTS:
                                msg += _(", first match is a cancelling match")
                            elif first_match.outcome is ec.MatchOutcome.DROP_MESSAGE:
                                msg += _(", first match drops the message")
                            if groups := message_match_groups_text(first_match.result):
                                msg += _(", match groups of decisive match: %(groups)s") % {
                                    "groups": groups
                                }
                            if have_match:
                                msg += _(
                                    ", but it is overruled by a match in a previous rule pack."
                                )
                                icon = StaticIcon(IconNames.checkmark_plus)
                            else:
                                icon = StaticIcon(IconNames.checkmark)
                                have_match = True
                    html.static_icon(icon, title=msg)
                    if unknown_matches := pack_match.unknown_matches:
                        html.static_icon(
                            StaticIcon(IconNames.warning),
                            title=ungettext(
                                "This might be wrong, because the simulator cannot tell whether "
                                "%(count)d rule of this pack matches: %(reason)s",
                                "This might be wrong, because the simulator cannot tell whether "
                                "%(count)d rules of this pack match: %(reason)s",
                                len(unknown_matches),
                            )
                            % {"count": len(unknown_matches), "reason": unknown_matches[0].reason},
                        )

                table.cell(_("ID"), id_)
                # The page escapes the title, e.g. "&" as "&amp;".
                table.cell(_("Title"), rule_pack["title"], search_text=rule_pack["title"])

                if self._edition is Edition.ULTIMATEMT:
                    table.cell(_("Customer"))
                    if "customer" in rule_pack:
                        html.write_text_permissive(customer_api().get_customer_name(rule_pack))

                rule_count = "%d" % len(rule_pack["rules"])
                # The URL of the link tells the rule list, which would match every row.
                table.cell(
                    _("Rules"),
                    HTMLWriter.render_a(rule_count, href=rules_url),
                    css=["number"],
                    search_text=rule_count,
                )

                table.cell(_("Hits"), str(rule_pack_hits[nr]), css=["number"])

    def _filter_mkeventd_rule_packs(
        self, search_expression: str, rule_packs: Iterable[ec.ECRulePack]
    ) -> dict[int, list[ec.Rule]]:
        """The positions of the rule packs the search finds, with the rules it finds in them"""
        found_packs: dict[int, list[ec.Rule]] = {}
        for nr, rule_pack_ in enumerate(rule_packs):
            rule_pack = cast(ec.ECRulePackSpec, rule_pack_)
            if (
                search_expression in rule_pack["id"].lower()
                or search_expression in rule_pack["title"].lower()
            ):
                found_packs.setdefault(nr, [])
            for rule in rule_pack.get("rules", []):
                match = rule.get("match", "")
                if not isinstance(match, str):  # TODO: Remove when we have CompiledRule
                    raise ValueError(f"attribute match of rule {rule['id']} already compiled")
                if any(
                    search_expression in searchable_rule_item.lower()
                    for searchable_rule_item in (rule["id"], rule.get("description", ""), match)
                ):
                    found_rules = found_packs.setdefault(nr, [])
                    found_rules.append(rule)
        return found_packs


def _rule_match_text(outcome: ec.MatchOutcome) -> str:
    match outcome:
        case ec.MatchOutcome.NEW_EVENT:
            return _("This rule matches.")
        case ec.MatchOutcome.CANCEL_EVENTS:
            return _("This rule does a cancelling match.")
        case ec.MatchOutcome.DROP_MESSAGE:
            return _("This rule matches and drops the message.")
        case ec.MatchOutcome.SKIP_PACK:
            return _("This rule matches and skips the rest of this rule pack.")


class ModeEventConsoleRules(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_rules"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.edit"]

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleRulePacks

    @override
    def _breadcrumb_url(self) -> str:
        # The rule editor passes the search on to the rule list it returns to.
        return _rules_url(self._rule_pack_ref, self._search_expression())

    @override
    def _from_vars(self) -> None:
        self._rule_pack_nr, self._rule_pack, self._rule_pack_ref = self._requested_rule_pack()

    @override
    def title(self) -> str:
        return _("Rule pack %(title)s") % {"title": self._rule_pack["title"]}

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        return PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="rules",
                    title=_("Rules"),
                    topics=list(self._page_menu_topics_rules()),
                ),
                PageMenuDropdown(
                    name="related",
                    title=_("Related"),
                    topics=[
                        PageMenuTopic(
                            title=_("Setup"),
                            entries=list(_page_menu_entries_related_ec(self.name())),
                        ),
                    ],
                ),
            ],
            breadcrumb=breadcrumb,
            inpage_search=PageMenuSearch(),
        )

    def _page_menu_topics_rules(self) -> Iterator[PageMenuTopic]:
        if not user.may("mkeventd.edit"):
            return

        yield PageMenuTopic(
            title=_("Add rule"),
            entries=[
                PageMenuEntry(
                    title=_("Add rule"),
                    icon_name=StaticIcon(IconNames.new),
                    item=make_simple_link(
                        makeuri_contextless(
                            request,
                            [
                                *rule_editor_vars(self._rule_pack_ref),
                                *_search_vars(self._search_expression()),
                            ],
                        )
                    ),
                    is_shortcut=True,
                    is_suggested=True,
                ),
            ],
        )

        yield PageMenuTopic(
            title=_("Rule pack"),
            entries=[
                PageMenuEntry(
                    title=_("Edit properties"),
                    icon_name=StaticIcon(IconNames.edit),
                    item=make_simple_link(
                        makeuri_contextless(request, rule_pack_editor_vars(self._rule_pack_ref))
                    ),
                ),
            ],
        )

    @override
    def action(self, config: Config) -> ActionResult:
        check_csrf_token(session, request, i18n=_)
        rules_url = _rules_url(self._rule_pack_ref, self._search_expression())

        if not transactions.check_transaction(request):
            return redirect(rules_url)

        id_to_mkp = _rule_pack_to_mkp_map(self._paths, self._edition)
        type_ = ec.RulePackType.type_of(self._rule_pack, id_to_mkp)
        pending_changes = _pending_changes_for_ec(config=config, acting_user=user.id)

        if request.var("_move_to"):
            rules = self._rule_pack["rules"]
            for move_nr, (rule, rule_ref) in enumerate(zip(rules, RuleRef.of(rules), strict=True)):
                move_var = "_move_to_" + rule_ref.form_value()
                if request.var(move_var):
                    other_pack_nr = RulePackRef.existing_position_in_form(
                        self._rule_pack_ids(),
                        move_var,
                        _("The requested rule pack does not exist."),
                    )
                    other_pack = self._rule_packs[other_pack_nr]
                    if _shares_rules(other_pack, self._rule_pack):
                        raise MKUserError(None, _("The rule is in this rule pack already."))

                    other_type_ = ec.RulePackType.type_of(other_pack, id_to_mkp)
                    other_pack = self._writable_rule_pack(other_pack_nr, other_type_)
                    self._rule_pack = self._writable_rule_pack(self._rule_pack_nr, type_)

                    other_pack["rules"] = [rule] + list(other_pack["rules"])

                    rules = list(self._rule_pack["rules"])
                    del rules[move_nr]
                    self._rule_pack["rules"] = rules

                    if other_type_ == ec.RulePackType.exported:
                        self._export_mkp_rule_pack(other_pack, config)
                    if type_ == ec.RulePackType.exported:
                        self._export_mkp_rule_pack(self._rule_pack, config)
                    self._save_rules(config)

                    self._add_change(
                        action_name="move-rule-to-pack",
                        text=_("Moved rule %(rule)s to pack %(pack)s")
                        % {"rule": rule["id"], "pack": other_pack["id"]},
                        pending_changes=pending_changes,
                    )
                    flash(
                        _("Moved rule %(rule)s to pack %(pack)s")
                        % {"rule": rule["id"], "pack": other_pack["title"]}
                    )
                    # Rendered for this request, the rule list would choose the same rule pack for
                    # the next rule with the ID of the moved one.
                    return redirect(rules_url)
            # The rule a rule pack was chosen for is gone, e.g. deleted meanwhile. Choosing the empty
            # entry of a dropdown moves nothing, though.
            if any(value for _varname, value in request.itervars("_move_to_")):
                raise MKUserError(None, _("The requested rule does not exist."))

        if self._event_simulation_action():
            return None

        if request.has_var("_delete"):
            nr = self._rule_to_change("_delete")
            self._rule_pack = self._writable_rule_pack(self._rule_pack_nr, type_)
            rules = list(self._rule_pack["rules"])

            self._add_change(
                action_name="delete-rule",
                text=_("Deleted rule %(rule_id)s") % {"rule_id": rules[nr]["id"]},
                pending_changes=pending_changes,
            )
            del rules[nr]

            self._rule_pack["rules"] = rules

            if type_ == ec.RulePackType.exported:
                self._export_mkp_rule_pack(self._rule_pack, config)
            self._save_rules(config)
            return redirect(rules_url)

        if request.has_var("_move"):
            _verify_not_searching()
            from_pos = self._rule_to_change("_move")
            _verify_order(
                _rule_ids(self._rule_pack["rules"]),
                _("The rules of this rule pack changed meanwhile, so please move the rule again."),
            )
            to_pos = request.get_integer_input_mandatory("_index")
            if not 0 <= to_pos < len(self._rule_pack["rules"]):
                raise MKUserError(
                    "_index",
                    _("There is no position %(nr)d to move the rule to.") % {"nr": to_pos},
                )

            self._rule_pack = self._writable_rule_pack(self._rule_pack_nr, type_)
            rules = list(self._rule_pack["rules"])

            rule = rules[from_pos]
            del rules[from_pos]  # make to_pos now match!
            rules[to_pos:to_pos] = [rule]

            self._rule_pack["rules"] = rules

            if type_ == ec.RulePackType.exported:
                self._export_mkp_rule_pack(self._rule_pack, config)
            self._save_rules(config)

            self._add_change(
                action_name="move-rule",
                text=_("Changed position of rule %(rule_id)s") % {"rule_id": rule["id"]},
                pending_changes=pending_changes,
            )
        return redirect(rules_url)

    def _rule_to_change(self, varname: str) -> int:
        """Returns the position of the rule with the ID of the variable"""
        return RuleRef.existing_position(
            _rule_ids(self._rule_pack["rules"]),
            varname,
            _("The requested rule does not exist."),
        )

    def _rule_action_url(self, action: str, rule: RuleRef, *more_vars: HTTPVariable) -> str:
        """The URL of the action of the rule list for the rule, which keeps the search of the list"""
        return makeactionuri_contextless(
            request,
            transactions.get(),
            [
                ("mode", "mkeventd_rules"),
                *self._rule_pack_ref.to_vars("rule_pack"),
                *rule.to_vars(action),
                *_search_vars(self._search_expression()),
                *more_vars,
            ],
            filename="wato.py",
        )

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        search_expression = self._search_expression()

        found_rules: list[ec.Rule]
        if search_expression:
            found_rules = self._filter_mkeventd_rules(search_expression, self._rule_pack)
        else:
            found_rules = []

        rules = self._rule_pack["rules"]

        # Simulator
        event = self._show_event_simulator()
        if not rules:
            html.show_message(_("This package does not yet contain any rules."))
            return

        move_choices = self._move_choices()
        if move_choices:
            with html.form_context("move_to", method="POST"):
                self._show_table(event, found_rules, rules, config.sites, move_choices)
                html.hidden_field("_move_to", "yes")
                html.hidden_fields()
        else:
            self._show_table(event, found_rules, rules, config.sites, move_choices)

    def _move_choices(self) -> list[Choice]:
        """The rule packs to offer moving the rules to, leaving out the ones sharing their rules"""
        return [
            (pack_ref.form_value(), pack["title"])
            for pack, pack_ref in zip(
                self._rule_packs, RulePackRef.of(self._rule_packs), strict=True
            )
            if not _shares_rules(pack, self._rule_pack)
        ]

    def _show_table(
        self,
        event: ec.Event | None,
        found_rules: list[ec.Rule],
        rules: Collection[ec.Rule],
        site_configs: SiteConfigurations,
        move_choices: Sequence[Choice],
    ) -> None:
        facilities = dict(syslog_facilities)

        # Show content of the rule pack
        with table_element(title=_("Rules"), css="ruleset", limit=0) as table:
            hits = _get_rule_stats_from_ec()
            simulator = (
                EventSimulator.for_event(event, site_configs, self._edition) if event else None
            )
            # A match in a previous rule pack overrules the matches in this one.
            have_match = simulator is not None and simulator.has_decisive_match(
                self._rule_packs[: self._rule_pack_nr]
            )
            order = _order_digest(_rule_ids(rules))
            search_vars = _search_vars(self._search_expression())
            for nr, (rule, rule_ref) in enumerate(zip(rules, RuleRef.of(rules), strict=True)):
                # Besides the found rules, the table shows the ones matching the search in other
                # columns. It might miss found ones, as it searches the HTML of the cells, e.g.
                # escaped text, and leaves out their ID, so they stay fixed.
                found = rule in found_rules
                table.row(css=["matches_search"] if found else [], fixed=found)
                delete_url = make_confirm_delete_link(
                    i18n=_,
                    url=self._rule_action_url("_delete", rule_ref),
                    title=_("Delete rule #%(nr)d") % {"nr": nr},
                    message=_("ID: %(id_)s") % {"id_": rule["id"]},
                    suffix=rule.get("description", ""),
                )
                # The rule editor passes the search on to the rule list it returns to.
                edit_url = makeuri_contextless(
                    request,
                    [*rule_editor_vars(self._rule_pack_ref, rule_ref), *search_vars],
                    filename="wato.py",
                )
                clone_url = makeuri_contextless(
                    request,
                    [*rule_editor_vars(self._rule_pack_ref, rule_ref, "clone_rule"), *search_vars],
                )

                table.cell("#", css=["narrow nowrap"])
                html.write_text_permissive(nr)
                table.cell(_("Actions"), css=["buttons"])
                html.icon_button(edit_url, _("Edit this rule"), StaticIcon(IconNames.edit))
                html.icon_button(
                    clone_url, _("Create a copy of this rule"), StaticIcon(IconNames.clone)
                )
                table.element_dragger_url(
                    "tr", base_url=self._rule_action_url("_move", rule_ref, ("_order", order))
                )
                html.icon_button(delete_url, _("Delete this rule"), StaticIcon(IconNames.delete))

                table.cell("", css=["buttons"])
                if rule.get("disabled"):
                    html.static_icon(
                        StaticIcon(IconNames.disabled),
                        title=_("This rule is currently disabled and will not be applied"),
                    )
                elif simulator:
                    result = simulator.match_rule(self._rule_pack, rule)
                    if isinstance(result, UnknownMatch):
                        html.static_icon(
                            StaticIcon(IconNames.warning),
                            title=_(
                                "The simulator cannot tell whether this rule matches: %(reason)s"
                            )
                            % {"reason": result.reason},
                        )
                    elif not isinstance(result, ec.MatchSuccess):
                        html.static_icon(
                            StaticIcon(IconNames.hyphen),
                            title=_("Rule does not match: %(reason)s") % {"reason": result.reason},
                        )
                    else:
                        if have_match:
                            msg = _("This rule matches, but is overruled by a previous match.")
                            icon = StaticIcon(IconNames.checkmark_plus)
                        else:
                            msg = _rule_match_text(ec.match_outcome(rule, result))
                            icon = StaticIcon(IconNames.checkmark)
                            have_match = True
                        if groups := message_match_groups_text(result):
                            msg += _(" Match groups: %(groups)s") % {"groups": groups}
                        html.static_icon(icon, title=msg)

                if rule.get("invert_matching"):
                    html.static_icon(
                        StaticIcon(IconNames.inverted), title=_("Matching is inverted in this rule")
                    )

                if rule.get("contact_groups") is not None:
                    html.static_icon(
                        StaticIcon(IconNames.contactgroups),
                        title=_("This rule attaches contact group(s) to the events: %(groups)s")
                        % {"groups": ", ".join(rule["contact_groups"]["groups"]) or _("(none)")},
                    )

                # The URL of the link tells the rule pack, which would match every row.
                table.cell(_("ID"), HTMLWriter.render_a(rule["id"], edit_url), search_text="")

                if self._edition is Edition.ULTIMATEMT:
                    table.cell(_("Customer"))
                    if "customer" in self._rule_pack:
                        html.write_text_permissive(
                            "{} ({})".format(
                                customer_api().get_customer_name(self._rule_pack),
                                _("Set by rule pack"),
                            )
                        )
                    else:
                        html.write_text_permissive(customer_api().get_customer_name(rule))

                # With the defaults for options a rule written by hand may lack, like the Event
                # Console applies it
                shown_rule = rule.copy()
                ec.add_gui_defaults(shown_rule)
                if rule.get("drop"):
                    table.cell(_("State"), css=["state statep nowrap"])
                    if rule["drop"] == "skip_pack":
                        html.write_text_permissive(_("Skip pack"))
                    else:
                        html.write_text_permissive(_("DROP"))
                else:
                    if isinstance(shown_rule["state"], tuple):
                        stateval: Literal["text_pattern", 0, 1, 2, 3, -1] = shown_rule["state"][0]
                    else:
                        stateval = shown_rule["state"]
                    txt = {
                        0: _("OK"),
                        1: _("WARN"),
                        2: _("CRIT"),
                        3: _("UNKNOWN"),
                        -1: _("(syslog)"),
                        "text_pattern": _("(set by message text)"),
                    }[stateval]
                    table.cell(
                        _("State"),
                        HTMLWriter.render_span(txt, class_="state_rounded_fill"),
                        css=["state state%s" % stateval],
                        search_text=txt,
                    )

                # Syslog priority
                if "match_priority" in rule:
                    prio_from, prio_to = rule["match_priority"]
                    if prio_from == prio_to:
                        prio_text = syslog_priorities[prio_from][1]
                    else:
                        prio_text = (
                            syslog_priorities[prio_from][1][:2]
                            + ".."
                            + syslog_priorities[prio_to][1][:2]
                        )
                else:
                    prio_text = ""
                table.cell(_("Priority"), prio_text)

                # Syslog Facility
                table.cell(_("Facility"))
                if "match_facility" in rule:
                    facnr = rule["match_facility"]
                    html.write_text_permissive(facilities[facnr])

                sl = shown_rule["sl"]["value"]
                table.cell(_("Service level"), dict(service_levels()).get(sl, sl))

                rh = hits.get(rule["id"], 0)
                table.cell(_("Hits"), str(rh) if hits else "", css=["number"])

                # Text to match
                match = rule.get("match")
                # ECRuleSpec the match type is wrong for the UI. In the config we only have str.
                # during EC runtime we may have a pattern in that field.
                assert not isinstance(match, re.Pattern)
                table.cell(_("Text to match"), match, search_text=match)

                # Description
                # The link to the context information has its title, e.g. "Context information".
                table.cell(_("Description"), search_text=rule.get("description", ""))
                url = rule.get("docu_url")
                if url:
                    html.icon_button(
                        url,
                        _("Context information about this rule"),
                        StaticIcon(IconNames.url),
                        target="_blank",
                    )
                    html.nbsp()
                html.write_text_permissive(rule.get("description", ""))

                # Move rule to other pack
                if move_choices:
                    # The rule packs to move the rule to would match every row.
                    table.cell(_("Move to pack..."), search_text="")
                    html.dropdown(
                        "_move_to_" + rule_ref.form_value(),
                        [("", ""), *move_choices],
                        ts_function=TSFunctionCall(function_name="submit_form_on_change"),
                    )

    def _filter_mkeventd_rules(
        self, search_expression: str, rule_pack: ec.ECRulePack
    ) -> list[ec.Rule]:
        return [
            rule
            for rule in rule_pack.get("rules", [])
            if (
                search_expression in rule["id"].lower()
                or search_expression in rule.get("description", "").lower()
                or search_expression in _get_match(rule).lower()
            )
        ]


# TODO: Remove when we have CompiledRule
def _get_match(rule: ec.Rule) -> str:
    value = rule.get("match", "")
    if not isinstance(value, str):  # TODO: Remove when we have CompiledRule
        raise ValueError(f"attribute match of rule {rule['id']} already compiled")
    return value


def _add_change_for_sites(
    *,
    action_name: str,
    text: str,
    rule_or_rulepack: DictionaryModel | ec.ECRulePackSpec,
    config_domain: ConfigDomainEventConsole,
    pending_changes: PendingChanges,
    edition: Edition,
) -> None:
    """In case of Ultimate with multi-tenancy, add the changes only for the customer's sites if customer is configured"""
    customer_id: str | None = rule_or_rulepack.get("customer")
    if edition is Edition.ULTIMATEMT and customer_id is not None:
        sites_ = list(customer_api().get_sites_of_customer(customer_id).keys())
    else:
        sites_ = _get_event_console_sync_sites()

    pending_changes.add(
        Change(
            action_name=action_name,
            text=text,
            domains=[config_domain.ident()],
        ),
        ChangeScope.sites(sites_),
    )


class ModeEventConsoleEditRulePack(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_edit_rule_pack"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.edit"]

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleRulePacks

    @override
    def _from_vars(self) -> None:
        if request.has_var("edit"):
            # Links from before rule packs were addressed by their ID, e.g. bookmarks, would add one.
            raise MKUserError("edit", _("The link to this rule pack is outdated."))
        self._edit_nr: int | None  # missing -> new rule pack
        self._rule_pack: ec.ECRulePack
        if request.has_var("rule_pack"):
            self._edit_nr = self._requested_rule_pack_position("rule_pack")
            self._rule_pack = self._rule_packs[self._edit_nr]
            id_to_mkp = _rule_pack_to_mkp_map(self._paths, self._edition)
            self._type = ec.RulePackType.type_of(self._rule_pack, id_to_mkp)
        else:
            self._edit_nr = None
            self._rule_pack = ec.default_rule_pack(rules=[])
            # Not the type of the rule pack of an MKP with the same ID, which would fix the ID and
            # title.
            self._type = ec.RulePackType.internal

    @override
    def title(self) -> str:
        if self._edit_nr is None:
            return _("Add rule pack")
        return _("Edit rule pack %(rule_pack_id)s") % {
            "rule_pack_id": self._rule_packs[self._edit_nr]["id"]
        }

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        menu = make_simple_form_page_menu(
            _("Rule pack"), breadcrumb, form_name="rule_pack", button_name="_save"
        )
        menu.dropdowns.insert(
            1,
            PageMenuDropdown(
                name="related",
                title=_("Related"),
                topics=[
                    PageMenuTopic(
                        title=_("Setup"),
                        entries=list(_page_menu_entries_related_ec(self.name())),
                    ),
                ],
            ),
        )
        return menu

    @override
    def action(self, config: Config) -> ActionResult:
        if not transactions.check_transaction(request):
            return redirect(mode_url("mkeventd_rule_packs"))

        existing_rules = self._rule_pack["rules"]

        elements = self._form_elements()
        vs = vs_mkeventd_rule_pack(elements)
        rule_pack_dict = vs.from_html_vars("rule_pack")
        vs.validate_value(rule_pack_dict, "rule_pack")
        if self._edition is Edition.ULTIMATEMT and "customer" in rule_pack_dict:
            self._rule_pack = ec.ECRulePackSpec(
                id=rule_pack_dict["id"],
                title=rule_pack_dict["title"],
                disabled=rule_pack_dict["disabled"],
                rules=existing_rules,
                customer=rule_pack_dict["customer"],
            )
        else:
            self._rule_pack = ec.ECRulePackSpec(
                id=rule_pack_dict["id"],
                title=rule_pack_dict["title"],
                disabled=rule_pack_dict["disabled"],
                rules=existing_rules,
            )

        if self._edit_nr is not None and self._type is ec.RulePackType.unmodified_mkp:
            rp = self._rule_packs[self._edit_nr]
            assert isinstance(rp, ec.MkpRulePackProxy)
            # Only the fields of the form count, e.g. not the customer of an MKP made with another
            # edition, and a missing option counts with the editor's default.
            form_keys = [key for key, _vs in elements]
            stored = {key: rp.get(key) for key in form_keys}
            stored["disabled"] = ec.rule_pack_disabled(rp)
            if all(rule_pack_dict.get(key) == stored[key] for key in form_keys):
                # Unchanged, it stays the rule pack of the MKP instead of becoming a modified copy.
                return redirect(mode_url("mkeventd_rule_packs"))

        new_id = self._rule_pack["id"]

        # Make sure that ID is unique. Several rule packs may have the same ID already, and the ID
        # of one of an MKP is fixed, so only a new ID needs to be unique.
        if (self._edit_nr is None or new_id != self._rule_packs[self._edit_nr]["id"]) and any(
            other_rule_pack["id"] == new_id for other_rule_pack in self._rule_packs
        ):
            raise MKUserError("rule_pack_p_id", _("A rule pack with this ID already exists."))

        if self._edit_nr is None:
            self._rule_packs.insert(0, self._rule_pack)
        elif self._type is ec.RulePackType.exported:
            rp = self._rule_packs[self._edit_nr]
            assert isinstance(rp, ec.MkpRulePackProxy)
            rp.rule_pack = self._rule_pack
            self._export_mkp_rule_pack(self._rule_pack, config)
        else:
            # Like changing its rules, this replaces an unmodified rule pack of an MKP by a modified
            # copy, leaving the files of the MKP alone.
            self._rule_packs[self._edit_nr] = self._rule_pack

        self._save_rules(config)

        pending_changes = _pending_changes_for_ec(config=config, acting_user=user.id)
        if self._edit_nr is None:
            _add_change_for_sites(
                action_name="new-rule-pack",
                text=_("Created new rule pack with ID %(rule_pack_id)s")
                % {"rule_pack_id": self._rule_pack["id"]},
                rule_or_rulepack=self._rule_pack,
                config_domain=self._config_domain,
                pending_changes=pending_changes,
                edition=self._edition,
            )
        else:
            _add_change_for_sites(
                action_name="edit-rule-pack",
                text=_("Modified rule pack %(rule_pack_id)s")
                % {"rule_pack_id": self._rule_pack["id"]},
                rule_or_rulepack=self._rule_pack,
                config_domain=self._config_domain,
                pending_changes=pending_changes,
                edition=self._edition,
            )
        return redirect(mode_url("mkeventd_rule_packs"))

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        with html.form_context("rule_pack"):
            vs = vs_mkeventd_rule_pack(self._form_elements())
            vs.render_input("rule_pack", dict(self._rule_pack))
            vs.set_focus("rule_pack")
            html.hidden_fields()

    def _form_elements(self) -> list[DictionaryEntry]:
        if self._type == ec.RulePackType.internal:
            return _rule_pack_elements(self._edition)
        return _rule_pack_elements(
            self._edition, fixed_id=self._rule_pack["id"], fixed_title=self._rule_pack["title"]
        )


class ModeEventConsoleEditRule(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_edit_rule"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.edit"]

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleRules

    @override
    def _from_vars(self) -> None:
        for varname in ("edit", "clone"):
            if request.has_var(varname):
                # Links from before rules were addressed by their ID, e.g. bookmarks, would add one.
                raise MKUserError(varname, _("The link to this rule is outdated."))
        if not request.has_var("rule_pack"):
            # In links from multisite views the rule pack is not known.
            # We just know the rule id and need to find the pack ourselves.
            rule_id = request.get_str_input_mandatory("rule_id")
            editor_vars = next(
                (
                    vars_
                    for rule, vars_ in rules_with_editor_vars(self._rule_packs)
                    if rule["id"] == rule_id
                ),
                None,
            )
            if editor_vars is None:
                raise MKUserError("rule_id", _("The rule you are trying to edit does not exist."))
            # The form passes them on to saving the rule.
            for varname, value in editor_vars:
                request.set_var(varname, str(value))

        self._rule_pack_nr, self._rule_pack, self._rule_pack_ref = self._requested_rule_pack()

        rule_ids = _rule_ids(self._rule_pack["rules"])
        self._edit_nr = (  # missing -> new rule
            RuleRef.existing_position(
                rule_ids, "edit_rule", _("The rule you are trying to edit does not exist.")
            )
            if request.has_var("edit_rule")
            else None
        )
        self._clone_nr: int | None  # Only needed in 'new' mode
        if not request.has_var("clone_rule"):
            self._clone_nr = None
        elif request.has_var("_transid"):
            # Saving the copy needs the original only for the position of the copy, and another
            # user may have deleted it meanwhile. The copy comes first then, like a new rule.
            self._clone_nr = RuleRef.from_request("clone_rule").position_in(rule_ids)
        else:
            self._clone_nr = RuleRef.existing_position(
                rule_ids, "clone_rule", _("The rule you are trying to copy does not exist.")
            )

        if self._edit_nr is None:
            self._rule = ec.Rule({})
            if self._clone_nr is not None:
                self._rule.update(list(self._rule_pack["rules"])[self._clone_nr])
        else:
            self._rule = list(self._rule_pack["rules"])[self._edit_nr]

    @override
    def title(self) -> str:
        if self._edit_nr is None:
            return _("Add rule")
        return _("Edit rule %(rule_id)s") % {"rule_id": self._rule["id"]}

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        menu = make_simple_form_page_menu(
            _("Rule"), breadcrumb, form_name="rule", button_name="_save"
        )
        menu.dropdowns.insert(
            1,
            PageMenuDropdown(
                name="related",
                title=_("Related"),
                topics=[
                    PageMenuTopic(
                        title=_("Setup"),
                        entries=list(_page_menu_entries_related_ec(self.name())),
                    ),
                ],
            ),
        )
        return menu

    @override
    def action(self, config: Config) -> ActionResult:
        rules_url = _rules_url(self._rule_pack_ref, self._search_expression())
        if not transactions.check_transaction(request):
            return redirect(rules_url)

        vs = self._valuespec(config.sites)
        rule = vs.from_html_vars("rule")
        vs.validate_value(dict(rule), "rule")
        if self._edit_nr is not None and self._rule["id"] != rule["id"]:
            raise MKUserError(
                "rule_p_id", _("It is not allowed to change the ID of an existing rule.")
            )
        if self._edit_nr is None:
            for pack in self._rule_packs:
                for r in pack["rules"]:
                    if r["id"] == rule["id"]:
                        raise MKUserError(
                            "rule_p_id",
                            _(
                                "A rule with this ID already exists in rule pack <b>%(pack_title)s</b>."
                            )
                            % {"pack_title": pack["title"]},
                        )
        try:
            with warnings.catch_warnings(action="error", category=FutureWarning):
                num_groups = re.compile(rule["match"]).groups

        except FutureWarning as e:
            warnings.warn(f"{e} in {rule['match']}", RegexFutureWarning)
            num_groups = re.compile(rule["match"]).groups

        except Exception:
            raise MKUserError("rule_p_match", _("Invalid regular expression"))
        if num_groups > 9:
            raise MKUserError(
                "rule_p_match",
                _(
                    "You matching text has too many regular expression subgroups. "
                    "Only nine are allowed."
                ),
            )

        if "count" in rule and "expect" in rule:
            raise MKUserError(
                "rule_p_expect_USE",
                _("You cannot use counting and expecting at the same time in the same rule."),
            )

        if "expect" in rule and "delay" in rule:
            raise MKUserError(
                "rule_p_expect_USE",
                _("You cannot use expecting and delay at the same time in the same rule, sorry."),
            )

        # Make sure that number of group replacements do not exceed number
        # of groups in regex of match
        num_repl = 9
        while num_repl > num_groups:
            repl = "\\%d" % num_repl
            for name, value in rule.items():
                if name.startswith("set_") and isinstance(value, str) and repl in value:
                    raise MKUserError(
                        "rule_p_" + name,
                        _(
                            "You are using the replacement reference <tt>\\%(num_repl)d</tt>, "
                            "but your match text has only %(num_groups)d subgroups."
                        )
                        % {"num_repl": num_repl, "num_groups": num_groups},
                    )
            num_repl -= 1

        if self._edition is Edition.ULTIMATEMT and "customer" in self._rule_pack:
            with contextlib.suppress(KeyError):
                del rule["customer"]

        id_to_mkp = _rule_pack_to_mkp_map(self._paths, self._edition)
        type_ = ec.RulePackType.type_of(self._rule_pack, id_to_mkp)
        self._rule_pack = self._writable_rule_pack(self._rule_pack_nr, type_)
        rules = list(self._rule_pack["rules"])

        if self._edit_nr is not None:
            rules[self._edit_nr] = rule
        elif self._clone_nr is not None:
            rules[self._clone_nr : self._clone_nr] = [rule]
        else:
            rules[0:0] = [rule]

        self._rule_pack["rules"] = rules

        if type_ == ec.RulePackType.exported:
            self._export_mkp_rule_pack(self._rule_pack, config)
        self._save_rules(config)

        pending_changes = _pending_changes_for_ec(config=config, acting_user=user.id)
        if self._edit_nr is None:
            _add_change_for_sites(
                action_name="new-rule",
                text=("Created new event correlation rule with id %s") % rule["id"],
                rule_or_rulepack=rule,
                config_domain=self._config_domain,
                pending_changes=pending_changes,
                edition=self._edition,
            )
        else:
            _add_change_for_sites(
                action_name="edit-rule",
                text=("Modified event correlation rule %s") % rule["id"],
                rule_or_rulepack=rule,
                config_domain=self._config_domain,
                pending_changes=pending_changes,
                edition=self._edition,
            )
        return redirect(rules_url)

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        with html.form_context("rule"):
            vs = self._valuespec(config.sites)
            vs.render_input("rule", dict(self._rule))
            vs.set_focus("rule")
            html.hidden_fields()

    def _valuespec(self, site_configs: SiteConfigurations) -> Dictionary:
        return _vs_mkeventd_rule(site_configs, self._edition, self._rule_pack.get("customer"))


class ModeEventConsoleStatus(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_status"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return []

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleRulePacks

    @override
    def title(self) -> str:
        return _("Local server status")

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        return PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="related",
                    title=_("Related"),
                    topics=[
                        PageMenuTopic(
                            title=_("Setup"),
                            entries=list(_page_menu_entries_related_ec(self.name())),
                        ),
                    ],
                ),
            ],
            breadcrumb=breadcrumb,
        )

    @override
    def action(self, config: Config) -> ActionResult:
        if not user.may("mkeventd.switchmode"):
            return None

        new_mode: Literal["sync", "takeover"] = "takeover"

        if request.has_var("_switch_sync"):
            new_mode = "sync"

        LivestatusClient(sites.live()).command(ECSwitchMode(mode=new_mode), omd_site())
        log_audit(
            action="mkeventd-switchmode",
            message="Switched replication slave mode to %s" % new_mode,
            user_id=user.id,
            use_git=config.wato_use_git,
        )
        flash(_("Switched to %(new_mode)s mode") % {"new_mode": new_mode})
        return None

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)

        warning = _("The Event Console daemon is currently not running. ")
        warning += _(
            "Please make sure that you have activated it with <tt>omd config set MKEVENTD on</tt> before starting this site."
        )

        if not daemon_running():
            html.show_warning(warning)
            return

        status = get_local_ec_status()
        if not status:
            html.show_warning(warning)
            return

        repl_mode = status["status_replication_slavemode"]
        html.h3(_("Current status of local Event Console"))
        html.open_ul()
        html.li(_("Event daemon is running."))
        html.open_li()
        html.write_text_permissive("%s: " % _("Current replication mode"))
        html.open_b()
        html.write_text_permissive(
            {
                "sync": _("synchronize"),
                "takeover": _("Takeover!"),
            }.get(repl_mode, _("central / standalone"))
        )
        html.close_b()
        html.close_li()
        if repl_mode in ["sync", "takeover"]:
            html.open_li()
            html.write_text_permissive(
                _("Status of last synchronization: <b>%(status)s</b>")
                % {"status": status["status_replication_success"] and _("Success") or _("Failed!")}
            )
            html.close_li()
            last_sync = status["status_replication_last_sync"]
            if last_sync:
                html.li(
                    _("Last successful sync %(seconds)d seconds ago.")
                    % {"seconds": time.time() - last_sync}
                )
            else:
                html.li(_("No successful synchronization so far."))

        html.close_ul()

        if user.may("mkeventd.switchmode"):
            with html.form_context(
                "switch",
                require_confirmation=RequireConfirmation(
                    html=_("Do you really want to switch the event daemon mode?")
                ),
            ):
                if repl_mode == "sync":
                    html.button("_switch_takeover", _("Switch to Takeover mode!"))
                elif repl_mode == "takeover":
                    html.button("_switch_sync", _("Switch back to sync mode!"))
                html.hidden_fields()


ConfigVariableGroupEventConsoleGeneric = ConfigVariableGroup(
    title=_l("Event Console: generic"),
    sort_index=18,
    icon=IconNames.event_console,
    description=_l("Configures general Event Console settings"),
)


ConfigVariableGroupEventConsoleLogging = ConfigVariableGroup(
    title=_l("Event Console: logging & diagnose"),
    sort_index=19,
    icon=IconNames.event_console,
    description=_l("Configures Event Console logging and diagnostic settings"),
)


ConfigVariableGroupEventConsoleSNMP = ConfigVariableGroup(
    title=_l("Event Console: SNMP traps"),
    sort_index=20,
    icon=IconNames.event_console,
    description=_l("Configures how the Event Console receives SNMP traps"),
)


def _get_event_console_sync_sites() -> list[SiteId]:
    """Returns a list of site ids which gets the Event Console configuration replicated"""
    return [s[0] for s in get_event_console_site_choices()]


def _reset_rule_hit_counters() -> bool:
    """Resets the hit counters of all rules on the sites running the rules, telling whether any
    site reset them

    The rule lists add up the hits of all sites. Sites without a connection, e.g. ones disabled in
    the "Site status" snap-in, keep their counters, and so do sites being down or failing to take
    the command, e.g. ones gone down meanwhile. Their hits count again once the rule lists reach
    them, so a warning names them, instead of an error, as the others reset theirs already. The
    Event Console resets the counters of a changed rule itself, once it is in effect."""
    client = LivestatusClient(sites.live())
    sync_sites = _get_event_console_sync_sites()
    failed_sites: list[SiteId] = []
    for site in sync_sites:
        try:
            client.command(ECResetCounters(), site)
        # The former for a site without a connection, the latter also for a site known to be down
        except MKLivestatusConfigError, MKLivestatusSocketError:
            failed_sites.append(site)
    if failed_sites:
        flash(
            _("Could not reset the rule hit counters on these sites: %(sites)s")
            % {"sites": ", ".join(failed_sites)},
            msg_type="warning",
        )
    return len(failed_sites) < len(sync_sites)


def _pending_changes_for_ec(*, config: Config, acting_user: UserId | None) -> PendingChanges:
    return make_pending_changes(
        activation_sites=activation_sites(config.sites),
        local_site=omd_site(),
        acting_user=acting_user,
        use_git=config.wato_use_git,
    )


@dataclass
class MIBInfo:
    size: int
    name: ec.MibName | None
    """The name of the MIB the file defines, unless its header tells none"""
    organization: str


class ModeEventConsoleMIBs(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_mibs"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.config"]

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleRulePacks

    @override
    def title(self) -> str:
        return _("SNMP MIBs for trap translation")

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        return PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="mibs",
                    title=_("MIBs"),
                    topics=[
                        PageMenuTopic(
                            title=_("Add MIBs"),
                            entries=[
                                PageMenuEntry(
                                    title=_("Add one or multiple MIBs"),
                                    icon_name=StaticIcon(IconNames.new),
                                    item=make_simple_link(
                                        makeuri_contextless(
                                            request,
                                            [("mode", "mkeventd_upload_mibs")],
                                        )
                                    ),
                                    is_shortcut=True,
                                    is_suggested=True,
                                ),
                            ],
                        ),
                        PageMenuTopic(
                            title=_("On selected MIBs"),
                            entries=[
                                PageMenuEntry(
                                    title=_("Delete MIBs"),
                                    shortcut_title=_("Delete selected MIBs"),
                                    icon_name=StaticIcon(IconNames.delete),
                                    item=make_confirmed_form_submit_link(
                                        form_name="bulk_delete_form",
                                        button_name="_bulk_delete_custom_mibs",
                                        title=_("Delete selected MIBs"),
                                    ),
                                    is_shortcut=True,
                                    is_suggested=True,
                                ),
                            ],
                        ),
                    ],
                ),
                PageMenuDropdown(
                    name="related",
                    title=_("Related"),
                    topics=[
                        PageMenuTopic(
                            title=_("Setup"),
                            entries=list(_page_menu_entries_related_ec(self.name())),
                        ),
                    ],
                ),
            ],
            breadcrumb=breadcrumb,
        )

    @override
    def action(self, config: Config) -> ActionResult:
        check_csrf_token(session, request, i18n=_)

        if not transactions.check_transaction(request):
            return redirect(self.mode_url())

        pending_changes = _pending_changes_for_ec(config=config, acting_user=user.id)
        if filename := request.var("_delete"):
            if info := self._load_snmp_mibs(self._paths.local_mibs_dir.value).get(filename):
                self._delete_mib(filename, info.name, pending_changes=pending_changes)
        elif request.var("_bulk_delete_custom_mibs"):
            self._bulk_delete_custom_mibs_after_confirm(pending_changes=pending_changes)

        return redirect(self.mode_url())

    def _bulk_delete_custom_mibs_after_confirm(self, *, pending_changes: PendingChanges) -> None:
        custom_mibs = self._load_snmp_mibs(self._paths.local_mibs_dir.value)
        selected_custom_mibs: list[str] = []
        for varname, _value in request.itervars(prefix="_c_mib_"):
            if html.get_checkbox(varname):
                filename = varname.split("_c_mib_")[-1]
                if filename in custom_mibs:
                    selected_custom_mibs.append(filename)

        for filename in selected_custom_mibs:
            self._delete_mib(filename, custom_mibs[filename].name, pending_changes=pending_changes)

    def _delete_mib(
        self, filename: str, mib_name: ec.MibName | None, *, pending_changes: PendingChanges
    ) -> None:
        self._add_change(
            action_name="delete-mib",
            text=_("Deleted MIB %(filename)s") % {"filename": filename},
            pending_changes=pending_changes,
        )
        pyc_suffix = f".cpython-{sys.version_info.major}{sys.version_info.minor}.pyc"
        compiled_mibs_dir = self._paths.compiled_mibs_dir.value
        # The compiler names the compiled module like the definition, not like the file, which may
        # be named like the compiled module of another MIB.
        names = [] if mib_name is None else [Path(mib_name)]
        for path in {
            compiled_mibs_dir / p
            for f in names
            for p in (
                f.with_suffix(".py"),
                ("__pycache__" / f).with_suffix(pyc_suffix),
            )
        } | {self._paths.local_mibs_dir.value / filename}:
            path.unlink(missing_ok=True)

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        for mib_path, title, deletable in self._mib_dirs():
            if deletable:
                with html.form_context("bulk_delete_form", method="POST"):
                    self._show_mib_table(
                        mib_path, title, deletable, table_row_limit=config.table_row_limit
                    )
                    html.hidden_fields()
                    html.end_form()
            else:
                self._show_mib_table(
                    mib_path, title, deletable, table_row_limit=config.table_row_limit
                )

    def _show_mib_table(
        self, path: Path, title: str, deletable: bool, *, table_row_limit: int
    ) -> None:
        with table_element(
            "mibs_%s" % path, title, searchable=False, limit=table_row_limit
        ) as table:
            for filename, mib in sorted(self._load_snmp_mibs(path).items()):
                table.row()

                if deletable:
                    table.cell(
                        html.render_input(
                            "_toggle_group",
                            type_="button",
                            class_="checkgroup",
                            **ClickAction(action="selection_toggle_all_rows").data_attributes(),
                            value="X",
                        )
                    )
                    html.checkbox("_c_mib_%s" % filename, deflt=False)

                table.cell(_("Actions"), css=["buttons"])
                if deletable:
                    delete_url = make_confirm_delete_link(
                        i18n=_,
                        url=makeactionuri_contextless(
                            request,
                            transactions.get(),
                            [("mode", "mkeventd_mibs"), ("_delete", filename)],
                            filename="wato.py",
                        ),
                        title=_("Delete MIB file"),
                        message=_("File name: %(filename)s") % {"filename": str(filename)},
                        suffix=mib.name,
                    )
                    html.icon_button(delete_url, _("Delete this MIB"), StaticIcon(IconNames.delete))

                table.cell(_("File name"), filename)
                table.cell(_("MIB"), mib.name or "")
                table.cell(_("Organization"), mib.organization)
                table.cell(_("Size"), cmk.utils.render.fmt_bytes(mib.size), css=["number"])

    def _load_snmp_mibs(self, directory: Path) -> Mapping[str, MIBInfo]:
        return {
            path.name: self._parse_snmp_mib_header(path)
            for path in directory.glob("*")
            if not path.is_dir() and not path.name.startswith(".")
        }

    def _parse_snmp_mib_header(self, path: Path) -> MIBInfo:
        # Read up to the first "OBJECT IDENTIFIER" declaration, which comes after the definition.
        # Comments may mention "OBJECT IDENTIFIER", too.
        header: list[str] = []
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                header.append(line)
                if not line.lstrip().startswith("--") and "OBJECT IDENTIFIER" in line:
                    break  # seems the header is finished
        head = "".join(line for line in header if not line.lstrip().startswith("--"))
        # now try to extract some relevant information from the header
        return MIBInfo(
            size=path.stat().st_size,
            organization=(
                matches.group(1)
                if (matches := re.search('ORGANIZATION[^"]+"([^"]+)"', head, re.M))
                else ""
            ),
            # Like the upload, which names the compiled module like that, e.g. for deleting it.
            name=defined_module_name(header),
        )


class ModeEventConsoleUploadMIBs(ABCEventConsoleMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "mkeventd_upload_mibs"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["mkeventd.config"]

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeEventConsoleMIBs

    @override
    def title(self) -> str:
        return _("Upload SNMP MIBs")

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        menu = make_simple_form_page_menu(
            _("MIBs"),
            breadcrumb,
            form_name="upload_form",
            button_name="_save",
            save_title=_("Upload"),
        )
        menu.dropdowns.insert(
            1,
            PageMenuDropdown(
                name="related",
                title=_("Related"),
                topics=[
                    PageMenuTopic(
                        title=_("Setup"),
                        entries=list(_page_menu_entries_related_ec(self.name())),
                    ),
                ],
            ),
        )
        return menu

    @override
    def action(self, config: Config) -> ActionResult:
        check_csrf_token(session, request, i18n=_)

        if not request.uploaded_file("_upload_mib"):
            return None  # type: ignore[unreachable]
        filename, mimetype, content = request.uploaded_file("_upload_mib")
        if filename:
            try:
                flash(
                    self._upload_mib(
                        filename,
                        mimetype,
                        content,
                        pending_changes=_pending_changes_for_ec(config=config, acting_user=user.id),
                    )
                )
                return None
            except Exception as e:
                if config.debug:
                    raise
                raise MKUserError("_upload_mib", "%s" % e)
        return None

    def _upload_mib(
        self,
        filename: str,
        mimetype: str,
        content: bytes,
        *,
        pending_changes: PendingChanges,
    ) -> str:
        def add_change(stored_filename: str, msg: str) -> None:
            self._add_change(
                action_name="uploaded-mib",
                text=_("MIB %(filename)s: %(msg)s") % {"filename": stored_filename, "msg": msg},
                pending_changes=pending_changes,
            )

        return upload_mibs(
            filename,
            mimetype,
            content,
            make_compile_mib=_make_compile_mib,
            paths=self._paths,
            source_dirs=[path for path, _title, _deletable in self._mib_dirs()],
            # Saving every change right away gets the stored MIB files activated even if the
            # request dies before the rest of a zip file is uploaded.
            on_stored=add_change,
        )

    @override
    def page(self, config: Config) -> None:
        self._verify_ec_enabled(enabled=config.mkeventd_enabled)
        html.h3(_("Upload MIB file"))
        html.write_text_permissive(
            _(
                "Use this form to upload MIB files for translating incoming SNMP traps. "
                "You can upload single MIB files with the extension <tt>.mib</tt> or "
                "<tt>.txt</tt>, but you can also upload multiple MIB files at once by "
                "packing them into a <tt>.zip</tt> file. Only files in the root directory "
                "of the zip file will be processed.<br><br>"
            )
        )

        with html.form_context("upload_form", method="POST"):
            forms.header(_("Upload MIB file"))

            forms.section(_("Select file"), is_required=True)
            html.upload_file("_upload_mib")
            forms.end()

            html.hidden_fields()


def _make_compile_mib() -> CompileMib:
    # upload_mibs() compiles all MIBs of a zip file with it, so the parser is built only once.
    return MibCompiler().compile


def _page_menu_entries_related_ec(mode_name: str) -> Iterator[PageMenuEntry]:
    if mode_name != "mkeventd_rule_packs":
        yield PageMenuEntry(
            title=_("Rule packs"),
            icon_name=StaticIcon(IconNames.event_console),
            item=make_simple_link(
                makeuri_contextless(
                    request,
                    [("mode", "mkeventd_rule_packs")],
                )
            ),
        )

    if user.may("mkeventd.config") and user.may("wato.rulesets"):
        yield _page_menu_entry_rulesets()

    if mode_name != "mkeventd_status":
        yield _page_menu_entry_status()

    if user.may("mkeventd.config"):
        yield _page_menu_entry_settings(is_suggested=False)

    if mode_name != "mkeventd_mibs":
        yield _page_menu_entry_snmp_mibs()


def _rules_url(pack: RulePackRef, search_expression: str | None = None) -> str:
    """The URL of the rule list of the rule pack

    The rule list shows the rules the search finds, if any."""
    return makeuri_contextless(
        request,
        [("mode", "mkeventd_rules"), *pack.to_vars("rule_pack"), *_search_vars(search_expression)],
        filename="wato.py",
    )


def _search_vars(search_expression: str | None) -> list[HTTPVariable]:
    """The variable of the search of a list, if any"""
    return [("search", search_expression)] if search_expression else []


def _rule_pack_action_url(action: str, pack: RulePackRef, *more_vars: HTTPVariable) -> str:
    """The URL of the action of the rule pack list for the rule pack"""
    return makeactionuri_contextless(
        request,
        transactions.get(),
        [("mode", "mkeventd_rule_packs"), *pack.to_vars(action), *more_vars],
        filename="wato.py",
    )


def _rule_ids(rules: Iterable[ec.Rule]) -> list[str]:
    """The IDs of the rules, which their references and the digest of their order go by

    Like for RuleRef.of(), a rule without an ID has the empty one."""
    return [rule.get("id", "") for rule in rules]


def _order_digest(ids: Iterable[str]) -> str:
    """Tells the order of the rule packs or rules of a page with the variable "_order" of its moves

    Dropping a dragged one tells the position to move it to, which means another one once the order
    changed meanwhile, e.g. by another user. Like the references, it misses several with the same ID
    swapping places, as nothing else tells them apart."""
    return hashlib.sha256(repr(list(ids)).encode("utf-8")).hexdigest()


def _verify_order(ids: Iterable[str], outdated: str) -> None:
    """Refuses moving to a position of a page which showed another order, see _order_digest()"""
    if request.get_str_input_mandatory("_order") != _order_digest(ids):
        raise MKUserError(None, outdated)


def _verify_not_searching() -> None:
    """Refuses moving a rule on a page with a search, which the rule list doesn't offer

    With a search, the rule list shows only the rules it finds, so the position of a dragged one
    among them tells nothing about the others. Unlike the ones of the rule pack list, its action
    URLs carry the search."""
    if table_search_term():
        raise MKUserError(
            None,
            _(
                "The list shows only the rules the search finds, so please clear the search to "
                "move a rule."
            ),
        )


@request_memoize()
def _rule_pack_to_mkp_map(
    paths: ec.Paths, edition: Edition
) -> Mapping[str, cmk.mkp_tool.PackageName | None]:
    """The MKPs of the rule packs of installed MKPs, by the ID of the rule pack

    It reads all MKP manifests, which several parts of a request need. No action of the Setup pages
    of the EC installs or removes an MKP, so it stays the same for a request, and the callers share
    it read-only."""
    return (
        {}
        if edition is Edition.COMMUNITY
        else cmk.mkp_tool.id_to_mkp(
            cmk.mkp_tool.Installer(cmk.utils.paths.installed_packages_dir),
            cmk.mkp_tool.all_rule_pack_files(paths.mkp_rule_pack_dir.value),
            cmk.mkp_tool.PackagePart.EC_RULE_PACKS,
        )
    )


@request_memoize()
def _load_rule_packs(paths: ec.Paths, edition: Edition) -> list[ec.ECRulePack]:
    """Loads the rule packs, keeping only the first one referring to an export as such

    Hand-written rule packs may refer to an export several times, so may ones exported before
    exporting a rule pack with the ID of another one was refused. They share the rules of the
    export, so each further one becomes a rule pack with a copy of them, which the next change
    saves. The Event Console runs the same rules either way.

    Rule packs of MKPs listed several times, e.g. after resetting a modified one whose MKP was
    installed again, stay as they are, as changes to them go into modified copies anyway.

    Only the Setup pages tell exports from other rule packs and change their rules, so the other
    users of ec.load_rule_packs() need no copies: they only read the rule packs, or dissolve the
    proxies first. Telling exports apart needs the MKPs, which the Event Console doesn't read.
    So binding the proxies in ec.load_rule_packs(), which it reloads with, can't make the copies:
    Copying further proxies of MKPs would make their rule packs modified ones, and leaving out
    further proxies would change the rules it runs. Rule packs of MKPs still share their rules,
    see _shares_rules().

    The modes of a request share the rule packs, e.g. the ones of the breadcrumb, which loads them
    only once. An action changing them changes them for all of them."""
    rule_packs = list(ec.load_rule_packs(paths))
    proxy_ids = Counter(
        rule_pack.id_ for rule_pack in rule_packs if isinstance(rule_pack, ec.MkpRulePackProxy)
    )
    if all(count == 1 for count in proxy_ids.values()):
        # No two rule packs share an export, so there is no need to read all MKPs.
        return rule_packs
    id_to_mkp = _rule_pack_to_mkp_map(paths, edition)
    exported_ids: set[str] = set()
    for nr, rule_pack in enumerate(rule_packs):
        if (
            isinstance(rule_pack, ec.MkpRulePackProxy)
            and ec.RulePackType.type_of(rule_pack, id_to_mkp) is ec.RulePackType.exported
        ):
            if rule_pack.id_ in exported_ids:
                rule_packs[nr] = copy.deepcopy(rule_pack.get_rule_pack_spec())
            exported_ids.add(rule_pack.id_)
    return rule_packs


def _shares_rules(rule_pack: ec.ECRulePack, other: ec.ECRulePack) -> bool:
    """Whether the rule packs are the same one or share their rules

    Rule packs referring to the same rule pack of an MKP share its rules, also once saved, e.g. the
    ones of an MKP listed several times. For an export, _load_rule_packs() leaves only one rule pack
    referring to it, though."""
    return rule_pack is other or (
        isinstance(rule_pack, ec.MkpRulePackProxy)
        and isinstance(other, ec.MkpRulePackProxy)
        and rule_pack.id_ == other.id_
    )


def _page_menu_entry_rulesets() -> PageMenuEntry:
    return PageMenuEntry(
        title=_("Rules"),
        icon_name=StaticIcon(IconNames.rulesets),
        item=make_simple_link(
            makeuri_contextless(request, [("mode", "rulesets"), ("group", "eventconsole")])
        ),
    )


def _page_menu_entry_status() -> PageMenuEntry:
    return PageMenuEntry(
        title=_("Status"),
        icon_name=StaticIcon(IconNames.event_console_status),
        item=make_simple_link(makeuri_contextless(request, [("mode", "mkeventd_status")])),
    )


def _page_menu_entry_settings(is_suggested: bool) -> PageMenuEntry:
    return PageMenuEntry(
        title=_("Settings"),
        icon_name=StaticIcon(IconNames.configuration),
        is_shortcut=is_suggested,
        is_suggested=is_suggested,
        item=make_simple_link(
            makeuri_contextless(request, [], filename="event_console_settings.py")
        ),
    )


def _page_menu_entry_snmp_mibs() -> PageMenuEntry:
    return PageMenuEntry(
        title=_("SNMP MIBs"),
        icon_name=StaticIcon(IconNames.snmpmib),
        item=make_simple_link(makeuri_contextless(request, [("mode", "mkeventd_mibs")])),
    )


# .
#   .--Permissions---------------------------------------------------------.
#   |        ____                     _         _                          |
#   |       |  _ \ ___ _ __ _ __ ___ (_)___ ___(_) ___  _ __  ___          |
#   |       | |_) / _ \ '__| '_ ` _ \| / __/ __| |/ _ \| '_ \/ __|         |
#   |       |  __/  __/ |  | | | | | | \__ \__ \ | (_) | | | \__ \         |
#   |       |_|   \___|_|  |_| |_| |_|_|___/___/_|\___/|_| |_|___/         |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | Declaration of Event Console specific permissions for Multisite      |
#   '----------------------------------------------------------------------'

ConfigureECPermission = Permission(
    section=PERMISSION_SECTION_EVENT_CONSOLE,
    name="config",
    title=_l("Configuration of Event Console"),
    description=_l("This permission allows to configure the global settings of the Event Console."),
    defaults=["admin"],
)


ConfigureECRulesPermission = Permission(
    section=PERMISSION_SECTION_EVENT_CONSOLE,
    name="edit",
    title=_l("Configuration of event rules"),
    description=_l(
        "This permission allows the creation, modification and deletion of event correlation rules."
    ),
    defaults=["admin"],
)


ActivateECPermission = Permission(
    section=PERMISSION_SECTION_EVENT_CONSOLE,
    name="activate",
    title=_l("Activate changes for Event Console"),
    description=_l(
        "Activation of changes for the Event Console (rule modification, "
        "global settings) is done separately from the monitoring configuration "
        "and needs this permission."
    ),
    defaults=["admin"],
)

SwitchSlaveReplicationPermission = Permission(
    section=PERMISSION_SECTION_EVENT_CONSOLE,
    name="switchmode",
    title=_l("Switch remote site replication mode"),
    description=_l(
        "This permission is only useful if the Event Console is set up "
        "as a replication unit. It allows a manual switch between sync "
        "and takeover mode."
    ),
    defaults=["admin"],
)


class MainModuleEventConsole(ABCMainModule):
    @property
    @override
    def mode_or_url(self) -> str:
        return "mkeventd_rule_packs"

    @property
    @override
    def topic(self) -> MainModuleTopic:
        return MainModuleTopicEvents

    @property
    @override
    def title(self) -> str:
        return _("Event Console")

    @property
    @override
    def icon(self) -> StaticIcon | DynamicIcon:
        return StaticIcon(IconNames.event_console)

    @property
    @override
    def permission(self) -> None | str:
        return "mkeventd.edit"

    @property
    @override
    def description(self) -> str:
        return _("Manage event classification and correlation rules for the Event Console")

    @property
    @override
    def sort_index(self) -> int:
        return 20

    @property
    @override
    def enabled(self) -> bool:
        return active_config.mkeventd_enabled

    @property
    @override
    def is_show_more(self) -> bool:
        return True


# .
#   .--Settings & Rules----------------------------------------------------.
#   | ____       _   _   _                       ____        _             |
#   |/ ___|  ___| |_| |_(_)_ __   __ _ ___   _  |  _ \ _   _| | ___  ___   |
#   |\___ \ / _ \ __| __| | '_ \ / _` / __|_| |_| |_) | | | | |/ _ \/ __|  |
#   | ___) |  __/ |_| |_| | | | | (_| \__ \_   _|  _ <| |_| | |  __/\__ \  |
#   ||____/ \___|\__|\__|_|_| |_|\__, |___/ |_| |_| \_\\__,_|_|\___||___/  |
#   |                            |___/                                     |
#   +----------------------------------------------------------------------+
#   | Declarations for global settings of EC parameters and of a rule for  |
#   | active checks that query the EC status of a host.                    |
#   '----------------------------------------------------------------------'


ConfigVariableEventConsole = ConfigVariable(
    group=ConfigVariableGroupSiteManagement,
    primary_domain=ConfigDomainOMD,
    ident="site_mkeventd",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=MultipleChoiceExtended(
            elements=[
                MultipleChoiceElementExtended(
                    name="SNMPTRAP", title=Title("Receive SNMP traps (UDP/162)")
                ),
                MultipleChoiceElementExtended(
                    name="SYSLOG", title=Title("Receive Syslog messages (UDP/514)")
                ),
                MultipleChoiceElementExtended(
                    name="SYSLOG_TCP", title=Title("Receive Syslog messages (TCP/514)")
                ),
            ],
            title=Title("Listen for incoming messages via"),
            prefill=DefaultValue([]),
            no_element_label=Label("Enabled, no listening ports defined"),
        ),
        title=Title("Event Console"),
        help_text=Help(
            "This option enables the Event Console - The event processing and "
            "classification daemon of Checkmk. You can also configure whether "
            "or not the Event Console shal listen for incoming SNMP traps or "
            "syslog messages. Please note that only a single Checkmk site per "
            "Checkmk server can listen for such messages."
        ),
        label=Label("Event Console enabled"),
        none_label=Label("Event Console disabled"),
    ),
)

ConfigVariableEventConsoleRemoteStatus = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="remote_status",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=FSTuple(
            elements=[
                FSInteger(
                    title=Title("Port number:"),
                    help_text=Help(
                        "If you are running the Event Console as a non-root (such as in an OMD site) "
                        "please choose port number greater than 1024."
                    ),
                    custom_validate=[validators.NumberInRange(min_value=1, max_value=65535)],
                    prefill=DefaultValue(6558),
                ),
                BooleanChoice(
                    title=Title("Security"),
                    label=Label("allow execution of commands and actions via TCP"),
                    help_text=Help(
                        "Without this option the access is limited to querying the current "
                        "and historic event status."
                    ),
                    prefill=DefaultValue(False),
                ),
                OptionalChoice(
                    parameter_form=FSList(
                        help_text=Help(
                            "The access to the event status via TCP will only be allowed from "
                            "this source IP addresses or an IPv4/IPv6 network "
                            "in the notation X.X.X.X/Bits or X:X:.../Bits for IPv6"
                        ),
                        element_template=String(custom_validate=[validate_ip_network]),
                        custom_validate=[validators.LengthInRange(min_value=1)],
                    ),
                    label=Label(
                        "Restrict access to the following source IPv4/IPv6 addresses/networks"
                    ),
                    none_label=Label("access unrestricted"),
                ),
            ],
        ),
        title=Title("Access to event status via TCP"),
        help_text=Help(
            "In graphical user interface (GUI) setups, if you want "
            '<a href="%(url)s">event status checks</a> for hosts that live on a '
            "remote site you need to activate remote access to the event "
            "status socket via TCP. This allows to query the current event "
            "status via TCP. If you do not restrict this to queries also "
            "event actions are possible from remote. This feature is not "
            "used by the event status checks nor by GUI, so we propose "
            "not allowing commands via TCP."
        )
        % {"url": "wato.py?mode=edit_ruleset&varname=active_checks%3Amkevents"},
        none_label=Label("no access via TCP"),
    ),
)

ConfigVariableEventConsoleReplication = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="replication",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=fs.Dictionary(
            elements={
                "master": DictElement(
                    required=True,
                    parameter_form=FSTuple(
                        title=Title("Central Event Console"),
                        help_text=Help(
                            "Specify the host name or IP address of the central Event Console that you want to replicate from. The port number must be the same as set in the central site in <i>Access to event status via TCP</i>."
                        ),
                        elements=[
                            String(
                                title=Title("Host name/IP address of central Event Console:"),
                                custom_validate=[validators.LengthInRange(min_value=1)],
                            ),
                            FSInteger(
                                title=Title("TCP Port number of status socket:"),
                                custom_validate=[
                                    validators.NumberInRange(min_value=1, max_value=65535)
                                ],
                                prefill=DefaultValue(6558),
                            ),
                        ],
                    ),
                ),
                "interval": DictElement(
                    required=True,
                    parameter_form=FSInteger(
                        title=Title("Replication interval"),
                        help_text=Help(
                            "The replication will be triggered each this number of seconds"
                        ),
                        label=Label("Do a replication every"),
                        unit_symbol="sec",
                        custom_validate=[validators.NumberInRange(min_value=1)],
                        prefill=DefaultValue(10),
                    ),
                ),
                "connect_timeout": DictElement(
                    required=True,
                    parameter_form=FSInteger(
                        title=Title("Connect timeout"),
                        help_text=Help("TCP connect timeout for connecting to the central site"),
                        label=Label("Try bringing up TCP connection for"),
                        unit_symbol="sec",
                        custom_validate=[validators.NumberInRange(min_value=1)],
                        prefill=DefaultValue(10),
                    ),
                ),
                "takeover": DictElement(
                    parameter_form=FSInteger(
                        title=Title("Automatic takeover"),
                        help_text=Help(
                            "If you enable this option, the remote site will automatically take over and enable event processing if the central site is unreachable for the configured number of seconds."
                        ),
                        label=Label("Takeover after a central site downtime of"),
                        unit_symbol="sec",
                        custom_validate=[validators.NumberInRange(min_value=1)],
                        prefill=DefaultValue(30),
                    ),
                ),
                "fallback": DictElement(
                    parameter_form=FSInteger(
                        title=Title("Automatic fallback"),
                        help_text=Help(
                            "If you enable this option, the remote site will automatically fallback from takeover mode to remote mode if the central site is reachable again within the selected number of seconds since the previous unreachability (not since the takeover)"
                        ),
                        label=Label("Fallback if central comes back within"),
                        unit_symbol="sec",
                        custom_validate=[validators.NumberInRange(min_value=1)],
                        prefill=DefaultValue(60),
                    ),
                ),
                "disabled": DictElement(
                    parameter_form=_fs_fixed_true(
                        title=Title("Currently disable replication"),
                        label=Label("Replication is disabled"),
                        help_text=Help(
                            "This allows you to disable the replication without losing "
                            "your settings. If you check this box, then no replication "
                            "will be done and the Event Console will act as its own central site."
                        ),
                    ),
                ),
                "logging": DictElement(
                    parameter_form=_fs_fixed_true(
                        title=Title("Log replication events"),
                        label=Label("logging is enabled"),
                        help_text=Help(
                            "Enabling this option will create detailed log entries for all "
                            "replication activities of the remote site. If disabled only problems "
                            "will be logged."
                        ),
                    ),
                ),
            },
        ),
        title=Title("Enable replication from a central"),
    ),
)


_TIME_SPAN_MAGNITUDES = [
    fs.TimeMagnitude.DAY,
    fs.TimeMagnitude.HOUR,
    fs.TimeMagnitude.MINUTE,
    fs.TimeMagnitude.SECOND,
]

ConfigVariableEventConsoleRetentionInterval = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="retention_interval",
    form_spec=lambda context: fs.TimeSpan(  # noqa: ARG005
        title=Title("State retention interval"),
        help_text=Help(
            "In this interval the event daemon will save its state to disk, so that you won't lose your current event "
            "state in case of a crash."
        ),
        displayed_magnitudes=_TIME_SPAN_MAGNITUDES,
    ),
)

ConfigVariableEventConsoleHousekeepingInterval = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="housekeeping_interval",
    form_spec=lambda context: fs.TimeSpan(  # noqa: ARG005
        title=Title("Housekeeping interval"),
        help_text=Help(
            "From time to time the eventd checks for messages that are expected to "
            "be seen on a regular base, for events that time out and yet for "
            "count periods that elapse. Here you can specify the regular interval "
            "for that job."
        ),
        displayed_magnitudes=_TIME_SPAN_MAGNITUDES,
    ),
)

ConfigVariableEventConsoleSqliteHousekeepingInterval = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="sqlite_housekeeping_interval",
    form_spec=lambda context: fs.TimeSpan(  # noqa: ARG005
        title=Title("Event Console housekeeping interval"),
        help_text=Help(
            "From time to time the Event Console history requires maintenance. "
            "For example, it needs to clean up old data, optimize the storage and "
            "defragment the data. Here you can specify the regular interval "
            "for that job."
        ),
        displayed_magnitudes=_TIME_SPAN_MAGNITUDES,
    ),
)

ConfigVariableEventConsoleSqliteFreelistSize = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="sqlite_freelist_size",
    form_spec=lambda context: fs.DataSize(  # noqa: ARG005
        title=Title("Event Console history fragmentation limit size"),
        help_text=Help(
            "Event Console history can become fragmented over time. "
            "So if the total size of deleted entries reaches this number "
            "the Event Console history will be cleaned up."
        ),
        custom_validate=[
            validators.NumberInRange(
                min_value=1 * 1024 * 1024,
                max_value=100 * 1024 * 1024 * 1024,
            )
        ],
        displayed_magnitudes=(
            fs.IECMagnitude.BYTE,
            fs.IECMagnitude.KIBI,
            fs.IECMagnitude.MEBI,
            fs.IECMagnitude.GIBI,
        ),
    ),
)

ConfigVariableEventConsoleStatisticsInterval = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="statistics_interval",
    form_spec=lambda context: fs.TimeSpan(  # noqa: ARG005
        title=Title("Statistics interval"),
        help_text=Help(
            "The event daemon keeps statistics about the rate of messages, events "
            "rule hits, and other stuff. These values are updated in the interval "
            "configured here and are available in the sidebar snap-in <i>Event Console "
            "performance</i>."
        ),
        displayed_magnitudes=_TIME_SPAN_MAGNITUDES,
    ),
)

ConfigVariableEventConsoleLogMessages = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="log_messages",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Syslog-like message logging"),
        label=Label("Log all messages into Syslog-like log files"),
        help_text=Help(
            "When this option is enabled, then <b>every</b> incoming message is being logged into the directory <tt>messages</tt> in the Event Consoles state directory. The log file rotation is analog to that of the history log files. Please note that if you have lots of incoming messages then these files can get very large."
        ),
    ),
)

ConfigVariableEventConsoleRuleOptimizer = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="rule_optimizer",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Optimize rule execution"),
        label=Label("enable optimized rule execution"),
        help_text=Help("This option turns on a faster algorithm for matching events to rules. "),
    ),
)

ConfigVariableEventConsoleActions = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="actions",
    form_spec=lambda context: FSList(  # noqa: ARG005
        element_template=fs.Dictionary(
            title=Title("Action"),
            elements={
                "id": DictElement(
                    required=True,
                    parameter_form=String(
                        title=Title("Action ID"),
                        help_text=Help(
                            "A unique ID of this action that is used as an internal "
                            "reference in the configuration. Changing the ID is not "
                            "possible if still rules refer to this ID."
                        ),
                        custom_validate=id_validators(),
                    ),
                ),
                "title": DictElement(
                    required=True,
                    parameter_form=String(
                        title=Title("Title"),
                        help_text=Help("A descriptive title of this action."),
                        field_size=fs.FieldSize.LARGE,
                        custom_validate=[validators.LengthInRange(min_value=1)],
                    ),
                ),
                "disabled": DictElement(
                    required=True,
                    parameter_form=BooleanChoice(
                        title=Title("Disable"),
                        label=Label("Currently disable execution of this action"),
                        prefill=DefaultValue(False),
                    ),
                ),
                "hidden": DictElement(
                    required=True,
                    parameter_form=BooleanChoice(
                        title=Title("Hide from Status GUI"),
                        label=Label("Do not offer this action as a command on open events"),
                        help_text=Help(
                            "If you enabled this option, then this action will not "
                            "be available as an interactive user command. It is usable "
                            "as an ad-hoc action when a rule fires, nevertheless."
                        ),
                        prefill=DefaultValue(False),
                    ),
                ),
                "action": DictElement(
                    required=True,
                    parameter_form=fs.CascadingSingleChoice(
                        title=Title("Type of Action"),
                        help_text=Help("Choose the type of action to perform"),
                        prefill=DefaultValue("email"),
                        elements=[
                            fs.CascadingSingleChoiceElement(
                                name="email",
                                title=Title("Send email"),
                                parameter_form=fs.Dictionary(
                                    help_text=Help(
                                        "The Event Console sends the email with the <tt>mail</tt> "
                                        "command. If the command still runs after a minute, the "
                                        "Event Console kills it."
                                    ),
                                    elements={
                                        "to": DictElement(
                                            required=True,
                                            parameter_form=String(
                                                title=Title("Recipient email address"),
                                                custom_validate=[
                                                    validators.LengthInRange(min_value=1)
                                                ],
                                            ),
                                        ),
                                        "subject": DictElement(
                                            required=True,
                                            parameter_form=String(
                                                title=Title("Subject"),
                                                field_size=fs.FieldSize.LARGE,
                                                custom_validate=[
                                                    validators.LengthInRange(min_value=1)
                                                ],
                                            ),
                                        ),
                                        "body": DictElement(
                                            required=True,
                                            parameter_form=fs.MultilineText(
                                                title=Title("Body"),
                                                help_text=_macros_help(),
                                                prefill=DefaultValue(""),
                                            ),
                                        ),
                                    },
                                ),
                            ),
                            fs.CascadingSingleChoiceElement(
                                name="script",
                                title=Title("Execute shell script"),
                                parameter_form=fs.Dictionary(
                                    elements={
                                        "script": DictElement(
                                            required=True,
                                            parameter_form=fs.MultilineText(
                                                title=Title("Script body"),
                                                help_text=_vars_help(),
                                                prefill=DefaultValue(""),
                                            ),
                                        ),
                                    },
                                ),
                            ),
                        ],
                    ),
                ),
            },
        ),
        title=Title("Actions (emails & scripts)"),
        help_text=Help(
            "Configure that possible actions that can be performed when a "
            "rule triggers and also manually by a user."
        ),
        add_element_label=Label("Add new action"),
        custom_validate=[_validate_referenced_action_ids],
    ),
    # TODO: Why? Can we drop this?
    allow_reset=False,
)

ConfigVariableEventConsoleArchiveOrphans = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="archive_orphans",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Force message archiving"),
        label=Label("Archive messages that do not match any rule"),
        help_text=Help(
            "When this option is enabled then messages that do not match "
            "a rule will be archived into the event history anyway (Messages "
            "that do match a rule will be archived always, as long as they are not "
            "explicitly dropped are being aggregated by counting.)"
        ),
    ),
)

ConfigVariableHostnameTranslation = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="hostname_translation",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Host name translation for incoming messages"),
        help_text=Help(
            "When the Event Console receives a message than the host name "
            "that is contained in that message will be translated using "
            "this configuration. This can be used for unifying host names "
            "from message with those of actively monitored hosts. Note: this translation "
            "is happening before any rule is being applied."
        ),
        elements={
            "drop_domain": DictElement(
                parameter_form=_fs_fixed_true(
                    title=Title("Convert FQHN"),
                    label=Label("Drop domain part (<tt>host123.foobar.de</tt> → <tt>host123</tt>)"),
                ),
            ),
            **{
                key: DictElement(parameter_form=parameter_form)
                for key, parameter_form in translation_form_spec_elements()
            },
        },
        migrate=_migrate_hostname_translation,
    ),
)


def _migrate_hostname_translation(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"Expected a dictionary, got {value!r}")
    if isinstance(regex := value.get("regex"), tuple):
        return {**value, "regex": [regex]}
    return value


def vs_ec_event_limit_actions(notify_txt: str) -> DropdownChoice:
    return DropdownChoice(
        title=_("Action"),
        help=_("Choose the action the Event Console should trigger once the limit is reached."),
        choices=[
            ("stop", _("Stop creating new events")),
            ("stop_overflow", _("Stop creating new events, create overflow event")),
            (
                "stop_overflow_notify",
                "{}, {}".format(_("Stop creating new events, create overflow event"), notify_txt),
            ),
            ("delete_oldest", _("Delete oldest event, create new event")),
        ],
        default_value="stop_overflow_notify",
    )


def vs_ec_rule_limit() -> Dictionary:
    return Dictionary(
        title=_("Rule limit"),
        help=_(
            "You can limit the number of current events created by a single "
            "rule here. This is meant to "
            "prevent you from too generous rules creating a lot of events.<br>"
            "Once the limit is reached, the Event Console will stop the rule "
            "creating new current events until the number of current "
            "events has been reduced to be below this limit. In the "
            "moment the limit is reached, the Event Console will notify "
            "the configured contacts of the rule or create a notification "
            "with empty contact information."
        ),
        elements=[
            (
                "limit",
                Integer(
                    title=_("Limit"),
                    minvalue=1,
                    default_value=1000,
                    unit=_("current events"),
                ),
            ),
            ("action", vs_ec_event_limit_actions("notify contacts in rule or fallback contacts")),
        ],
        optional_keys=[],
    )


def vs_ec_host_limit(title: str) -> Dictionary:
    return Dictionary(
        title=title,
        help=_(
            "You can limit the number of current events created by a single "
            "host here. This is meant to "
            "prevent you from message storms created by one device.<br>"
            "Once the limit is reached, the Event Console will block "
            "all future incoming messages sent by this host until the "
            "number of current "
            "events has been reduced to be below this limit. In the "
            "moment the limit is reached, the Event Console will notify "
            "the configured contacts of the host."
        ),
        elements=[
            (
                "limit",
                Integer(
                    title=_("Limit"),
                    minvalue=1,
                    default_value=1000,
                    unit=_("current events"),
                ),
            ),
            ("action", vs_ec_event_limit_actions("notify contacts of the host")),
        ],
        optional_keys=[],
    )


def _form_spec_ec_event_limit_actions(notify_txt: str) -> fs.SingleChoice:
    return fs.SingleChoice(
        title=Title("Action"),
        help_text=Help(
            "Choose the action the Event Console should trigger once the limit is reached."
        ),
        elements=[
            fs.SingleChoiceElement(name="stop", title=Title("Stop creating new events")),
            fs.SingleChoiceElement(
                name="stop_overflow", title=Title("Stop creating new events, create overflow event")
            ),
            fs.SingleChoiceElement(
                name="stop_overflow_notify",
                title=Title("Stop creating new events, create overflow event, %(notify)s")
                % {"notify": notify_txt},
            ),
            fs.SingleChoiceElement(
                name="delete_oldest", title=Title("Delete oldest event, create new event")
            ),
        ],
        prefill=DefaultValue("stop_overflow_notify"),
    )


def _form_spec_ec_limit(
    title: Title, help_text: Help, limit_prefill: int, notify_txt: str
) -> fs.Dictionary:
    return fs.Dictionary(
        title=title,
        help_text=help_text,
        elements={
            "limit": DictElement(
                required=True,
                parameter_form=FSInteger(
                    title=Title("Limit"),
                    unit_symbol="current events",
                    custom_validate=[validators.NumberInRange(min_value=1)],
                    prefill=DefaultValue(limit_prefill),
                ),
            ),
            "action": DictElement(
                required=True, parameter_form=_form_spec_ec_event_limit_actions(notify_txt)
            ),
        },
    )


ConfigVariableEventConsoleEventLimit = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="event_limit",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Limit amount of current events"),
        help_text=Help(
            "This option helps you to protect the Event Console from resource "
            "problems which may occur in case of too many current events at the "
            "same time."
        ),
        elements={
            "by_host": DictElement(
                required=True,
                parameter_form=_form_spec_ec_limit(
                    title=Title("Host limit"),
                    help_text=Help(
                        "You can limit the number of current events created by a single "
                        "host here. This is meant to "
                        "prevent you from message storms created by one device.<br>"
                        "Once the limit is reached, the Event Console will block "
                        "all future incoming messages sent by this host until the "
                        "number of current "
                        "events has been reduced to be below this limit. In the "
                        "moment the limit is reached, the Event Console will notify "
                        "the configured contacts of the host."
                    ),
                    limit_prefill=1000,
                    notify_txt="notify contacts of the host",
                ),
            ),
            "by_rule": DictElement(
                required=True,
                parameter_form=_form_spec_ec_limit(
                    title=Title("Rule limit"),
                    help_text=Help(
                        "You can limit the number of current events created by a single "
                        "rule here. This is meant to "
                        "prevent you from too generous rules creating a lot of events.<br>"
                        "Once the limit is reached, the Event Console will stop the rule "
                        "creating new current events until the number of current "
                        "events has been reduced to be below this limit. In the "
                        "moment the limit is reached, the Event Console will notify "
                        "the configured contacts of the rule or create a notification "
                        "with empty contact information."
                    ),
                    limit_prefill=1000,
                    notify_txt="notify contacts in rule or fallback contacts",
                ),
            ),
            "overall": DictElement(
                required=True,
                parameter_form=_form_spec_ec_limit(
                    title=Title("Overall current events"),
                    help_text=Help(
                        "To protect you against a continuously growing list of current "
                        "events created by different hosts or rules, you can configure "
                        "this overall limit of current events. All currently current events "
                        "are counted and once the limit is reached, no further events "
                        "will be currented which means that new incoming messages will be "
                        "dropped. In the moment the limit is reached, the Event Console "
                        "will create a notification with empty contact information."
                    ),
                    limit_prefill=10000,
                    notify_txt="notify all fallback contacts",
                ),
            ),
        },
    ),
)

ConfigVariableEventConsoleHistoryRotation = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="history_rotation",
    form_spec=lambda context: fs.SingleChoice(  # noqa: ARG005
        title=Title("Event history log file rotation"),
        help_text=Help(
            "Specify at which time period a new file for the event history will be created."
        ),
        elements=[
            fs.SingleChoiceElement(name="daily", title=Title("daily")),
            fs.SingleChoiceElement(name="weekly", title=Title("weekly")),
        ],
        prefill=DefaultValue("daily"),
    ),
)

ConfigVariableEventConsoleHistoryLifetime = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="history_lifetime",
    form_spec=lambda context: FSInteger(  # noqa: ARG005
        title=Title("Event history lifetime"),
        help_text=Help(
            "After this number of days old log files of the event history will be deleted."
        ),
        unit_symbol="days",
        custom_validate=[validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableEventConsoleSocketQueueLength = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="socket_queue_len",
    form_spec=lambda context: FSInteger(  # noqa: ARG005
        title=Title("Max. number of pending connections to the status socket"),
        help_text=Help(
            "When the graphical user interface (GUI) or the active check check_mkevents connects "
            "to the socket of the event daemon in order to retrieve information "
            "about current and historic events, then its connection request might "
            "be queued before being processed. This setting defines the number of unaccepted "
            "connections to be queued before refusing new connections."
        ),
        label=Label("max."),
        unit_symbol="pending connections",
        custom_validate=[validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableEventConsoleEventSocketQueueLength = ConfigVariable(
    group=ConfigVariableGroupEventConsoleGeneric,
    primary_domain=ConfigDomainEventConsole,
    ident="eventsocket_queue_len",
    form_spec=lambda context: FSInteger(  # noqa: ARG005
        title=Title("Max. number of pending connections to the event socket"),
        help_text=Help(
            "The event socket is an alternative way for sending events "
            "to the Event Console. It is used by the Checkmk logwatch check "
            "when forwarding log messages to the Event Console. "
            "This setting defines the number of unaccepted "
            "connections to be queued before refusing new connections."
        ),
        label=Label("max."),
        unit_symbol="pending connections",
        custom_validate=[validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableEventConsoleTranslateSNMPTraps = ConfigVariable(
    group=ConfigVariableGroupEventConsoleSNMP,
    primary_domain=ConfigDomainEventConsole,
    ident="translate_snmptraps",
    form_spec=lambda context: TransformDataForLegacyFormatOrRecomposeFunction(  # noqa: ARG005
        wrapped_form_spec=fs.CascadingSingleChoice(
            title=Title("Translate SNMP traps"),
            help_text=Help(
                "When this option is enabled all available SNMP MIB files will be used "
                "to translate the incoming SNMP traps. Information which cannot be "
                "translated, e.g. because a MIB is missing, are written untouched to "
                "the event message."
            ),
            prefill=DefaultValue("no_translation"),
            elements=[
                fs.CascadingSingleChoiceElement(
                    name="no_translation",
                    title=Title("Do not translate SNMP traps"),
                    parameter_form=fs.FixedValue(value=True, label=Label("")),
                ),
                fs.CascadingSingleChoiceElement(
                    name="translate",
                    title=Title("Translate SNMP traps using the available MIBs"),
                    parameter_form=fs.Dictionary(
                        elements={
                            "add_description": DictElement(
                                parameter_form=_fs_fixed_true(
                                    title=Title("Add OID descriptions"),
                                    label=Label("Append descriptions of OIDs to message texts"),
                                ),
                            ),
                        },
                    ),
                ),
            ],
        ),
        from_disk=_translate_snmptraps_from_disk,
        to_disk=_translate_snmptraps_to_disk,
    ),
)


def _translate_snmptraps_from_disk(value: object) -> tuple[str, object]:
    if value is False:
        return "no_translation", True
    if isinstance(value, tuple) and len(value) == 2 and value[0] is True:
        return "translate", value[1]
    raise ValueError(f"Expected False or (True, {{...}}), got {value!r}")


def _translate_snmptraps_to_disk(value: object) -> object:
    if not isinstance(value, tuple) or len(value) != 2:
        raise ValueError(f"Expected a (name, value) tuple, got {value!r}")
    match value:
        case ("no_translation", _):
            return False
        case ("translate", options):
            return True, options
        case _:
            raise ValueError(f"Unknown SNMP trap translation choice {value[0]!r}")


ConfigVariableEventConsoleSNMPCredentials = ConfigVariable(
    group=ConfigVariableGroupEventConsoleSNMP,
    primary_domain=ConfigDomainEventConsole,
    ident="snmp_credentials",
    form_spec=lambda context: FSList(  # noqa: ARG005
        element_template=fs.Dictionary(
            elements={
                "description": DictElement(
                    required=True,
                    parameter_form=String(title=Title("Description"), prefill=DefaultValue("")),
                ),
                "credentials": DictElement(
                    required=True,
                    parameter_form=TransformDataForLegacyFormatOrRecomposeFunction(
                        wrapped_form_spec=create_snmp_credentials(
                            title=Title("SNMP credentials"), default_value=None, for_ec=True
                        ),
                        from_disk=_reject_mismatching_snmpv3_tag,
                        to_disk=lambda value: value,
                    ),
                ),
                "engine_ids": DictElement(
                    parameter_form=FSList(
                        element_template=String(
                            custom_validate=[
                                validators.LengthInRange(min_value=2),
                                validators.MatchRegex(
                                    regex="^[A-Fa-f0-9]*$",
                                    error_msg=Message(
                                        "The engine IDs have to be configured as hex strings "
                                        "like 8000000001020304."
                                    ),
                                ),
                            ],
                        ),
                        title=Title("Engine IDs (only needed for SNMPv3)"),
                        help_text=Help(
                            "Each SNMPv3 device has its own engine ID. This is normally automatically generated, but can also be configured manually for some devices. As the engine ID is used for the encryption of SNMPv3 traps sent by the devices, Checkmk needs to know the engine ID to be able to decrypt the SNMP traps.<br>The engine IDs have to be configured as hex strings like <tt>8000000001020304</tt>."
                        ),
                        custom_validate=[validators.LengthInRange(min_value=1)],
                    ),
                ),
            },
        ),
        title=Title("Credentials for processing SNMP traps"),
        help_text=Help(
            "When you want to process SNMP traps with the Event Console it is "
            "necessary to configure the credentials to decrypt the incoming traps."
        ),
        no_element_label=Label("SNMP traps not configured"),
    ),
)

ConfigVariableEventConsoleDebugRules = ConfigVariable(
    group=ConfigVariableGroupEventConsoleLogging,
    primary_domain=ConfigDomainEventConsole,
    ident="debug_rules",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Debug rule execution"),
        label=Label("enable extensive rule logging"),
        help_text=Help(
            "This option turns on logging the execution of rules. For each message received "
            "the execution details of each rule are logged. This creates an immense "
            "volume of logging and should never be used in productive operation."
        ),
        prefill=DefaultValue(False),
    ),
)

ConfigVariableEventConsoleLogLevel = ConfigVariable(
    group=ConfigVariableGroupEventConsoleLogging,
    primary_domain=ConfigDomainEventConsole,
    ident="log_level",
    form_spec=lambda context: DictionaryExtended(
        title=Title("Log level"),
        help_text=Help(
            "You can configure the Event Console to log more details about its actions. "
            "This information is logged into the file <tt>%(path)s</tt>."
        )
        % {"path": str(context.site_neutral_log_dir / "mkeventd.log")},
        elements=_ec_log_level_elements(),
    ),
)


def _ec_log_level_elements() -> dict[str, DictElement[int]]:
    loggers = [
        (
            "cmk.mkeventd",
            Title("General messages"),
            Help("Log level for all log messages that are not in one of the categories below"),
        ),
        (
            "cmk.mkeventd.EventServer",
            Title("Processing of incoming events"),
            Help("Log level for the processing of all incoming events"),
        ),
        (
            "cmk.mkeventd.EventStatus",
            Title("Event database"),
            Help("Log level for managing already created events"),
        ),
        (
            "cmk.mkeventd.StatusServer",
            Title("Status queries"),
            Help("Log level for handling of incoming queries to the status socket"),
        ),
        (
            "cmk.mkeventd.lock",
            Title("Locking"),
            Help(
                "Log level for the locking mechanics. Setting this to debug will enable "
                "log entries for each lock/unlock action."
            ),
        ),
        (
            "cmk.mkeventd.EventServer.snmp",
            Title("SNMP trap processing"),
            Help(
                "Log level for the SNMP trap processing mechanics. Setting this to debug will enable "
                "detailed log entries for each received SNMP trap."
            ),
        ),
    ]
    return {
        component: DictElement(
            required=True,
            parameter_form=FSLogLevelChoice(
                title=title, help_text=help_text, prefill=DefaultValue(logging.INFO)
            ),
        )
        for component, title, help_text in loggers
    }


ConfigVariableEventLogRuleHits = ConfigVariable(
    group=ConfigVariableGroupEventConsoleLogging,
    primary_domain=ConfigDomainEventConsole,
    ident="log_rulehits",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Log rule hits"),
        label=Label("Log hits for rules in log of Event Console"),
        help_text=Help(
            "If you enable this option then every time an event matches a rule "
            "(by normal hit, cancelling, counting or dropping) a log entry will be written "
            "into the log file of the Event Console. Please be aware that this might lead to "
            "a large number of log entries. "
        ),
    ),
)

# TODO: Isn't this variable deprecated since 1.5? Investigate and drop/mark as deprecated
ConfigVariableEventConsoleConnectTimeout = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_connect_timeout",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Connect timeout to status socket of Event Console"),
        help_text=Help(
            "When the graphical user interface (GUI) connects the socket of the event daemon "
            "in order to retrieve information about current and historic events, "
            "then this timeout will be applied."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1, max_value=120)],
        unit_symbol="sec",
    ),
)

ConfigVariableEventConsolePrettyPrintRules = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_pprint_rules",
    form_spec=lambda context: BooleanChoice(  # noqa: ARG005
        title=Title("Pretty-Print rules in config file of Event Console"),
        label=Label("enable pretty-printing of rules"),
        help_text=Help(
            "When the Setup module of the Event Console saves rules to the file "
            "<tt>mkeventd.d/wato/rules.mk</tt>, it usually prints the Python "
            "representation of the rules-list into one single line by using the "
            "native Python code generator. Enabling this option switches to <tt>pprint</tt>, "
            "which nicely indents everything. While this is a bit slower for large "
            "rule sets, it makes debugging and manual editing simpler."
        ),
    ),
)

TITLE_MKEVENTD_NOTIFY_CONTACTGROUP = _("Send notifications to Event Console")


def _contact_group_elements() -> Sequence[SingleChoiceElementExtended[str]]:
    return [
        SingleChoiceElementExtended(
            name=name,
            title=Title(title),  # astrein: disable=localization
        )
        for name, title in sorted_contact_group_choices()
    ] + [
        SingleChoiceElementExtended(
            name="", title=Title("(don't send notifications to Event Console)")
        )
    ]


ConfigVariableEventConsoleNotifyContactgroup = ConfigVariable(
    group=ConfigVariableGroupNotifications,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_notify_contactgroup",
    form_spec=lambda context: SingleChoiceExtended[str](  # noqa: ARG005
        title=Title("Send notifications to Event Console"),
        label=Label("send notifications to contact group:"),
        help_text=Help(
            "If you select a contact group here, all notifications of "
            "hosts and services in that contact group will be sent to the "
            "Event Console. <b>Note</b>: you still need to create a rule "
            "matching those messages in order to have events created. "
            "<b>Note (2)</b>: If you are using the Checkmk Micro Core, "
            "this setting is deprecated. Please use the notification "
            "plug-in <i>Forward notification to Event Console</i> instead."
        ),
        elements=_contact_group_elements,
        prefill=DefaultValue(""),
        invalid_element_validation=InvalidElementValidator(mode=InvalidElementMode.KEEP),
    ),
    need_restart=True,
)

# For the notifications that mkevent sends to a remote Event Console, via IPv4 only
_validate_remote_event_console = HostAddressValidator(
    allow_host_name=False, allow_ipv6_address=False, allow_empty=False
)

ConfigVariableEventConsoleNotifyRemoteHost = ConfigVariable(
    group=ConfigVariableGroupNotifications,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_notify_remotehost",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=String(
            label=Label("IPv4 address of remote Event Console"),
            prefill=DefaultValue(""),
            custom_validate=[_validate_remote_event_console],
        ),
        title=Title("Send notifications to remote Event Console"),
        help_text=Help(
            "This will send the notification to a Checkmk Event Console on a remote host "
            "by using syslog. <b>Note</b>: this setting will only be applied if no Event "
            "Console is running locally in this site! That way you can use the same global "
            "settings on your central and decentralized system and makes distributed Setup "
            "easier. Please also make sure that <b>Send notifications to Event Console</b> "
            "is enabled."
        ),
        label=Label("Send to remote Event Console via syslog"),
        none_label=Label("Do not send to remote host"),
    ),
    need_restart=True,
)


ConfigVariableEventConsoleNotifyFacility = ConfigVariable(
    group=ConfigVariableGroupNotifications,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_notify_facility",
    form_spec=lambda context: SingleChoiceExtended[int](  # noqa: ARG005
        title=Title("Syslog facility for Event Console notifications"),
        help_text=Help(
            "When sending notifications from the monitoring system to the Event Console, "
            "the following syslog facility will be set for these messages. Choosing "
            "a unique facility makes the creation of rules easier."
        ),
        elements=[
            SingleChoiceElementExtended(
                name=value,
                title=Title(title),  # astrein: disable=localization
            )
            for value, title in syslog_facilities
        ],
        prefill=DefaultValue(16),
    ),
    need_restart=True,
)

ConfigVariableEventConsoleServiceLevels = ConfigVariable(
    group=ConfigVariableGroupNotifications,
    primary_domain=ConfigDomainGUI,
    ident="mkeventd_service_levels",
    form_spec=lambda context: FSList(  # noqa: ARG005
        element_template=FSTuple(
            elements=[
                FSInteger(
                    title=Title("internal ID"),
                    prefill=DefaultValue(0),
                    custom_validate=[validators.NumberInRange(min_value=0, max_value=100)],
                ),
                String(
                    title=Title("Name / Description"),
                    prefill=DefaultValue(""),
                    custom_validate=[validators.LengthInRange(min_value=1)],
                ),
            ],
            layout="horizontal",
        ),
        title=Title("Service levels"),
        help_text=Help(
            "Here, you can configure the list of possible service levels "
            "for hosts, services and events. A service level can be assigned "
            "to a host or service by configuration. The Event Console can "
            "configure each created event to have a specific service level. "
            "Internally the level is represented by an integer number. "
            "Note: a higher number represents a higher service level. "
            "This is important when filtering views by the service level."
            "<p>You can also attach service levels to hosts and services "
            "in the monitoring. These levels will then be sent to the "
            "Event Console when you forward notifications to it and will "
            "override the setting of the matching rule.</p>"
        ),
        custom_validate=[validators.LengthInRange(min_value=1)],
    ),
    need_restart=False,
)


class MainModuleEventConsoleRules(ABCMainModule):
    @property
    @override
    def enabled(self) -> bool:
        return False

    @property
    @override
    def mode_or_url(self) -> str:
        return makeuri_contextless_rulespec_group(request, "eventconsole")

    @property
    @override
    def topic(self) -> MainModuleTopic:
        return MainModuleTopicEvents

    @property
    @override
    def title(self) -> str:
        return _("Event Console rules")

    @property
    @override
    def icon(self) -> StaticIcon | DynamicIcon:
        return StaticIcon(
            IconNames.event_console,
            emblem="settings",
        )

    @property
    @override
    def permission(self) -> None | str:
        return "rulesets"

    @property
    @override
    def description(self) -> str:
        return _("Host and service rules related to the Event Console")

    @property
    @override
    def sort_index(self) -> int:
        return 40

    @property
    @override
    def is_show_more(self) -> bool:
        return True

    @classmethod
    @override
    def additional_breadcrumb_items(cls) -> Iterable[BreadcrumbItem]:
        yield BreadcrumbItem(
            title="Event Console rule packs",
            url=makeuri_contextless(
                request,
                [("mode", "mkeventd_rule_packs")],
                filename="wato.py",
            ),
            id="mkeventd_rule_packs",
        )


class RulespecGroupEventConsole(RulespecGroup):
    @property
    @override
    def name(self) -> str:
        return "eventconsole"

    @property
    @override
    def title(self) -> str:
        return _("Event Console rules")

    @property
    @override
    def help(self) -> str:
        return _("Host and service rules related to the Event Console")


def _valuespec_extra_host_conf__ec_event_limit() -> Transform:
    return Transform(
        valuespec=vs_ec_host_limit(title=_("Host event limit")),
        to_valuespec=lambda x: {"limit": int(x.split(":")[0]), "action": x.split(":")[1]},
        from_valuespec=lambda x: "%d:%s" % (x["limit"], x["action"]),
    )


ECEventLimitRulespec = HostRulespec(
    group=RulespecGroupEventConsole,
    name=RuleGroup.ExtraHostConf("_ec_event_limit"),
    valuespec=_valuespec_extra_host_conf__ec_event_limit,
)


def _valuespec_active_checks_mkevents() -> Dictionary:
    return Dictionary(
        title=_("Check event state in Event Console"),
        help=_(
            "This check is part of the Checkmk Event Console and monitors "
            "whether there are any open events for a particular host. "
            "The overall state of the service generated by the check reflects "
            "the most critical status of any open event for that host."
        ),
        elements=[
            (
                "hostspec",
                Alternative(
                    title=_("Host specification"),
                    elements=[
                        ListChoice(
                            title=_("Match the hosts with..."),
                            choices=[
                                ("$HOSTNAME$", _("Host name")),
                                ("$HOSTADDRESS$", _("IP address")),
                                ("$HOSTALIAS$", _("Alias")),
                            ],
                        ),
                        TextInput(allow_empty=False, title="Specify host explicitly"),
                    ],
                    default_value=["$HOSTNAME$", "$HOSTADDRESS$"],
                    help=_(
                        "When querying the event status, you can match events to a particular host "
                        "using the host name, the IP address, or the host alias. This is due to the "
                        "fact that various event sources (e.g. syslog, snmptrapd) may refer to the "
                        "same host using different specification methods. Alternatively, you can "
                        "specify an explicit host for which to show events. In an explicit "
                        "specification, a slash separates several hosts, e.g. "
                        "<tt>myhost/10.1.2.3</tt>. Macros like <tt>$HOSTALIAS$</tt> are inserted "
                        "as they are, so if the alias of a host contains a slash, "
                        "match the alias with the list above instead."
                    ),
                ),
            ),
            (
                "item",
                TextInput(
                    title=_("Item (used in service name)"),
                    help=_(
                        "If you enter an item name here, this will be used as "
                        'part of the service name after the prefix "Events ". '
                        "The prefix plus the configured item must result in a unique "
                        "service name per host. If you leave this empty either the "
                        'string provided in "Application" is used as item or the service '
                        'gets no item when the "Application" field is also not configured.'
                    ),
                    allow_empty=False,
                ),
            ),
            (
                "application",
                RegExp(
                    title=_("Application (regular expression)"),
                    help=_(
                        "If you enter an application name here then only "
                        "events for that application name are counted. You enter "
                        "a regular expression here that must match a <b>part</b> "
                        "of the application name. Use anchors <tt>^</tt> and <tt>$</tt> "
                        "if you need a complete match."
                    ),
                    allow_empty=False,
                    mode=RegExp.infix,
                    case_sensitive=False,
                ),
            ),
            (
                "ignore_acknowledged",
                FixedValue(
                    value=True,
                    title=_("Ignore acknowledged events for the service state computation"),
                    help=_(
                        "If you check this box, only open events determine the service state "
                        "and the last log message shown. The service summary still counts "
                        "both open and acknowledged events, e.g. "
                        "<tt>3 events (1 unacknowledged)</tt>."
                    ),
                    totext=_("only open events determine the service state"),
                ),
            ),
            (
                "remote",
                Alternative(
                    title=_("Access to the Event Console"),
                    elements=[
                        FixedValue(
                            value=None,
                            title=_("Connect to the local Event Console"),
                            totext=_("local connect"),
                        ),
                        # TODO: Let the rule choose the IP address family (any, IPv4 or IPv6) like
                        # the HTTP checks do. The check tries IPv6 first, so for an Event Console
                        # whose access list allows IPv4 only, users have to enter an IPv4 address
                        # here, which gives up resolving its host name.
                        Tuple(
                            elements=[
                                TextInput(
                                    title=_("Host name/IP address of Event Console:"),
                                    allow_empty=False,
                                ),
                                Integer(
                                    title=_("TCP Port number:"),
                                    minvalue=1,
                                    maxvalue=65535,
                                    default_value=6558,
                                ),
                            ],
                            title=_("Access via TCP"),
                            help=_(
                                "In a distributed setup where the Event Console is not running in the same "
                                "site as the host is monitored on, you need to access the remote Event Console "
                                "via TCP. Please make sure that this is activated in the global settings of "
                                "the Event Console. The default port number is 6558. A port after the "
                                "host, e.g. myhost:6559 or [2001:db8::1]:6559, overrides it. The check "
                                "tries IPv6 first, so if <i>Access to event status via TCP</i> of that "
                                "Event Console restricts the source addresses, allow the IPv6 addresses "
                                "of this site's host there, too."
                            ),
                        ),
                        TextInput(
                            title=_("Access via Unix socket"),
                            allow_empty=False,
                            size=64,
                        ),
                    ],
                    default_value=None,
                ),
            ),
            (
                "timeout",
                Integer(
                    title=_("Timeout"),
                    help=_(
                        "The check gives up after this time, 20 seconds by default. The check "
                        "timeout of the monitoring core, 60 seconds by default, must be longer."
                    ),
                    unit=_("seconds"),
                    minvalue=1,
                    maxvalue=3600,
                    default_value=20,
                ),
            ),
            (
                "show_last_log",
                DropdownChoice(
                    title=_("Show last log message"),
                    help=_(
                        "Display the last log message that lead to the worst state (i.e., the "
                        "current state of the service) and choose the display location. "
                        "Please note that log messages may contain sensitive information, "
                        "so displaying them on a service can lead to a security risk."
                    ),
                    choices=[
                        ("summary", _("In service summary")),
                        ("details", _("In service details")),
                        ("no", _("Don't show")),
                    ],
                    default_value="details",
                ),
            ),
        ],
        optional_keys=["application", "remote", "timeout", "ignore_acknowledged", "item"],
        ignored_keys=["less_verbose"],  # is deprecated
    )


ActiveCheckMKEventsRulespec = HostRulespec(
    group=RulespecGroupEventConsole,
    match_type="all",
    name=RuleGroup.ActiveChecks("mkevents"),
    valuespec=lambda: Migrate(
        valuespec=_valuespec_active_checks_mkevents(),
        migrate=lambda value: {"show_last_log": "summary"} | value,
    ),
)


def _sl_help() -> str:
    return _(
        "A service level is a number that describes the business impact of a host or "
        "service. This level can be used in rules for notifications, as a filter in "
        "views or as a criteria in rules for the Event Console. A higher service level "
        "is assumed to be more business critical. This rule set allows to assign service "
        "levels to hosts and/or services. Note: if you assign a service level to "
        "a host with the rule set <i>Service level of hosts</i>, then this level is "
        "inherited to all services that do <b>not</b> have explicitly assigned a service "
        "with the rule set <i>Service level of services</i>. Assigning no service level "
        "is equal to defining a level of 0.<br><br>The list of available service "
        "levels is configured via a <a href='%(url)s'>global option.</a>"
    ) % {"url": "global_settings.py?varname=mkeventd_service_levels"}


def _valuespec_extra_host_conf__ec_sl() -> DropdownChoice:
    return DropdownChoice(
        title=_("Service level of hosts"),
        help=_sl_help(),
        choices=service_levels,
    )


ExtraHostConfECSLRulespec = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name=RuleGroup.ExtraHostConf("_ec_sl"),
    valuespec=_valuespec_extra_host_conf__ec_sl,
)


def _valuespec_extra_service_conf__ec_sl() -> DropdownChoice:
    return DropdownChoice(
        title=_("Service level of services"),
        help=_sl_help()
        + _(
            " Note: if no service level is configured for a service "
            "then that of the host will be used instead (if configured)."
        ),
        choices=service_levels,
    )


ExtraServiceConfECSLRulespec = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("_ec_sl"),
    valuespec=_valuespec_extra_service_conf__ec_sl,
)


def _vs_contact(title: str) -> TextInput:
    return TextInput(
        title=title,
        help=_(
            "This rule set is useful if you send your monitoring notifications "
            "into the Event Console. The contact information that is set by this rule "
            "will be put into the resulting event in the Event Console. "
            "This does not transport contact objects or contact groups, but is a free "
            "comment field."
        )
        + _(
            " Note: if no contact information is configured for a service "
            "then that of the host will be used instead (if configured)."
        ),
        size=80,
        regex=r"^[^;'$|]*$",
        regex_error=_(
            "The contact information must not contain one of the characters "
            "<tt>;</tt> <tt>'</tt> <tt>|</tt> or <tt>$</tt>"
        ),
    )


def _valuespec_extra_host_conf__ec_contact() -> TextInput:
    return _vs_contact(_("Host contact information"))


ExtraHostConfECContact = HostRulespec(
    group=RulespecGroupEventConsole,
    name=RuleGroup.ExtraHostConf("_ec_contact"),
    valuespec=_valuespec_extra_host_conf__ec_contact,
)


def _valuespec_extra_service_conf__ec_contact() -> TextInput:
    return _vs_contact(title=_("Service contact information"))


ExtraServiceConfECContact = ServiceRulespec(
    group=RulespecGroupEventConsole,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("_ec_contact"),
    valuespec=_valuespec_extra_service_conf__ec_contact,
)


# .
#   .--Notifications-------------------------------------------------------.
#   |       _   _       _   _  __ _           _   _                        |
#   |      | \ | | ___ | |_(_)/ _(_) ___ __ _| |_(_) ___  _ __  ___        |
#   |      |  \| |/ _ \| __| | |_| |/ __/ _` | __| |/ _ \| '_ \/ __|       |
#   |      | |\  | (_) | |_| |  _| | (_| (_| | |_| | (_) | | | \__ \       |
#   |      |_| \_|\___/ \__|_|_| |_|\___\__,_|\__|_|\___/|_| |_|___/       |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | Stuff for sending monitoring notifications into the event console.   |
#   '----------------------------------------------------------------------'
def mkeventd_update_notification_configuration(
    hosts: Mapping[HostName, CollectedHostAttributes],  # noqa: ARG001
) -> None:
    contactgroup = active_config.mkeventd_notify_contactgroup
    remote_console = active_config.mkeventd_notify_remotehost

    if not remote_console:
        remote_console = ""

    path = cmk.utils.paths.nagios_conf_dir / "mkeventd_notifications.cfg"
    if not contactgroup and path.exists():
        path.unlink()
    elif contactgroup:
        store.save_text_to_file(
            path,
            """# Created by Checkmk Event Console
# This configuration will send notifications about hosts and
# services in the contact group '%(group)s' to the Event Console.

define contact {
    contact_name                   mkeventd
    alias                          "Notifications for Checkmk Event Console"
    contactgroups                  %(group)s
    host_notification_commands     mkeventd-notify-host
    service_notification_commands  mkeventd-notify-service
    host_notification_options      d,u,r
    service_notification_options   c,w,u,r
    host_notification_period       24X7
    service_notification_period    24X7
    email                          none
}

define command {
    command_name                   mkeventd-notify-host
    command_line                   mkevent -n %(facility)s '%(remote)s' $HOSTSTATEID$ '$HOSTNAME$' '' '$HOSTOUTPUT$' '$_HOSTEC_SL$' '$_HOSTEC_CONTACT$'
}

define command {
    command_name                   mkeventd-notify-service
    command_line                   mkevent -n %(facility)s '%(remote)s' $SERVICESTATEID$ '$HOSTNAME$' '$SERVICEDESC$' '$SERVICEOUTPUT$' '$_SERVICEEC_SL$' '$_SERVICEEC_CONTACT$' '$_HOSTEC_SL$' '$_HOSTEC_CONTACT$'
}
"""
            % {
                "group": contactgroup,
                "facility": active_config.mkeventd_notify_facility,
                "remote": remote_console,
            },
        )


#   .--Setup search--------------------------------------------------------.
#   |     ____       _                                         _           |
#   |    / ___|  ___| |_ _   _ _ __    ___  ___  __ _ _ __ ___| |__        |
#   |    \___ \ / _ \ __| | | | '_ \  / __|/ _ \/ _` | '__/ __| '_ \       |
#   |     ___) |  __/ |_| |_| | |_) | \__ \  __/ (_| | | | (__| | | |      |
#   |    |____/ \___|\__|\__,_| .__/  |___/\___|\__,_|_|  \___|_| |_|      |
#   |                         |_|                                          |
#   +----------------------------------------------------------------------+
#   | Searching of EC in setup search                                      |
#   '----------------------------------------------------------------------'
# .


class MatchItemGeneratorECRulePacksAndRules(ABCMatchItemGenerator):
    def __init__(
        self,
        name: str,
        rule_pack_loader: Callable[[], Iterable[ec.ECRulePack]],
    ) -> None:
        """The loader yields the rule packs with their proxies bound, like ec.load_rule_packs()"""
        super().__init__(name, provider="setup")
        self._rule_pack_loader = rule_pack_loader

    @override
    def generate_match_items(
        self, user_permissions: UserPermissions, _config: MatchItemConfig
    ) -> MatchItems:
        rule_packs = list(self._rule_pack_loader())
        for rule_pack, pack_ref in zip(
            dissolve_mkp_proxies(rule_packs), RulePackRef.of(rule_packs), strict=True
        ):
            rule_pack_title = rule_pack["title"]
            rule_pack_id = rule_pack["id"]
            yield MatchItem(
                title=f"{rule_pack_id} ({rule_pack_title})",
                topic=_("Event Console rule packs"),
                url=_rules_url(pack_ref),
                match_texts=[rule_pack_title, rule_pack_id],
            )
        for rule, editor_vars in rules_with_editor_vars(rule_packs):
            yield self._rule_to_match_item(
                rule, makeuri_contextless(request, editor_vars, filename="wato.py")
            )

    @staticmethod
    def _rule_to_match_item(rule: ec.Rule, url: str) -> MatchItem:
        id_ = rule["id"]
        description = rule.get("description")
        return MatchItem(
            title=id_ + ((description and f" ({description})") or ""),
            topic=_("Event Console rules"),
            url=url,
            match_texts=[id_] + [value for value in [description, rule.get("comment")] if value],
        )

    @staticmethod
    @override
    def is_affected_by_change(change_action_name: str) -> bool:
        # rule packs: new-rule-pack, edit-rule-pack, ...
        # rules within rule packs: new-rule, edit-rule, ...
        return "rule" in change_action_name

    @property
    @override
    def is_localization_dependent(self) -> bool:
        return False


MatchItemEventConsole = MatchItemGeneratorECRulePacksAndRules(
    "event_console",
    lambda: ec.load_rule_packs(ec.create_paths(cmk.utils.paths.omd_root)),
)


def _socket_path() -> Path:
    return cmk.utils.paths.omd_root / "tmp/run/mkeventd/status"


def daemon_running() -> bool:
    return _socket_path().exists()


def send_event(event: ec.Event) -> str:
    syslog_message_str = repr(
        ec.SyslogMessage(
            facility=event["facility"],
            severity=event["priority"],
            timestamp=time.time(),
            host_name=event["host"],
            application=event["application"],
            text=event["text"],
            ip_address=event["ipaddress"],
            service_level=event["sl"],
        )
    )
    LivestatusClient(sites.live()).command(ECCreate(message=syslog_message_str), event["site"])

    return syslog_message_str


def get_local_ec_status() -> dict[str, Any] | None:
    response = LocalConnection().query("GET eventconsolestatus")
    if len(response) == 1:
        return None  # In case the EC is not running, there may be some
    return dict(zip(response[0], response[1]))


def replication_mode() -> str:
    try:
        status = get_local_ec_status()
        if not status:
            return "stopped"
        return status["status_replication_slavemode"]
    except MKLivestatusSocketError:
        return "stopped"


# Only use this for master/slave replication. For status queries use livestatus
def query_ec_directly(query: bytes, connect_timeout: int) -> dict[str, Any]:
    response_text = b""
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(connect_timeout)
        sock.connect(str(_socket_path()))
        sock.sendall(query)
        sock.shutdown(socket.SHUT_WR)

        while True:
            chunk = sock.recv(8192)
            response_text += chunk
            if not chunk:
                break

        return ast.literal_eval(response_text.decode())
    except SyntaxError:
        raise MKGeneralException(
            _("Invalid response from event daemon: <pre>%(response_text)s</pre>")
            % {"response_text": response_text}
        )

    except Exception as e:
        raise MKGeneralException(
            _("Cannot connect to event daemon via %(socket_path)s: %(error)s")
            % {"socket_path": _socket_path(), "error": e}
        )


def form_spec() -> DictionaryExtended:
    return DictionaryExtended(
        title=Title("Forward to EC parameters"),
        elements={
            "facility": DictElement(
                parameter_form=SingleChoiceExtended(
                    title=Title("Syslog facility to use"),
                    help_text=Help(
                        "The notifications will be converted into syslog messages with "
                        "the facility that you choose here. In the Event Console you can "
                        "later create a rule matching this facility."
                    ),
                    elements=[
                        SingleChoiceElementExtended(
                            title=Title("%(title)s") % {"title": title},
                            name=ident,
                        )
                        for ident, title in syslog_facilities
                    ],
                ),
            ),
            "remote": DictElement(
                parameter_form=String(
                    title=Title("IP address of remote Event Console"),
                    help_text=Help(
                        "If you set this parameter then the notifications will be sent via "
                        "syslog/UDP (port 514) to a remote Event Console or syslog server."
                    ),
                    custom_validate=[_validate_remote_event_console],
                )
            ),
        },
    )
