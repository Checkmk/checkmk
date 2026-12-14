#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from typing import Any, Literal, override

import cmk.utils.paths
from cmk.ccc.hostaddress import HostName
from cmk.ccc.version import Edition
from cmk.checkengine.snmplib import SNMPBackendEnum
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKConfigError, MKUserError
from cmk.gui.form_specs import create_validation_error_for_mk_user_error
from cmk.gui.form_specs.generators.age import Age as FSAge
from cmk.gui.form_specs.generators.alternative_utils import enable_deprecated_alternative
from cmk.gui.form_specs.generators.host_address import HostAddressValidator
from cmk.gui.form_specs.generators.log_level import LogLevelChoice
from cmk.gui.form_specs.unstable import (
    CACertificate,
    CACertificateChoice,
    CACertificates,
    id_validators,
    LegacyValueSpec,
    not_empty,
    OptionalChoice,
)
from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
)
from cmk.gui.form_specs.unstable.legacy_converter import Tuple as FSTuple
from cmk.gui.groups import GroupName
from cmk.gui.http import request
from cmk.gui.i18n import _, _l, get_languages, translate_to_current_language
from cmk.gui.logged_in import user
from cmk.gui.theme.choices import theme_choices
from cmk.gui.type_defs import GlobalSettings
from cmk.gui.userdb import load_roles, show_mode_choices, validate_start_url
from cmk.gui.utils.temperature_unit import temperature_unit_choices, TemperatureUnit
from cmk.gui.valuespec import (
    Age,
    Alternative,
    CascadingDropdown,
    CascadingDropdownChoice,
    Checkbox,
    Dictionary,
    DropdownChoice,
    DropdownChoiceEntries,
    DualListChoice,
    ElementSelection,
    FixedValue,
    Float,
    HostAddress,
    IconSelector,
    Integer,
    IPNetwork,
    Labels,
    ListChoice,
    ListOf,
    ListOfStrings,
    ListOfTimeRanges,
    Migrate,
    MonitoringState,
    NetworkPort,
    Optional,
    PasswordSpec,
    RegExp,
    TextInput,
    TimeSpan,
    Transform,
    Tuple,
    ValueSpec,
)
from cmk.gui.views.icon import icon_and_action_registry
from cmk.gui.watolib.attributes import IPMIParameters, SNMPCredentials
from cmk.gui.watolib.bulk_discovery import fs_bulk_discovery
from cmk.gui.watolib.check_mk_automations import get_section_information_cached
from cmk.gui.watolib.config_domain_name import (
    ConfigVariable,
    ConfigVariableGroup,
    ConfigVariableGroupRegistry,
    ConfigVariableHint,
    ConfigVariableRegistry,
    GlobalSettingsContext,
)
from cmk.gui.watolib.config_domains import (
    ConfigDomainCACertificates,
    ConfigDomainCore,
    ConfigDomainGUI,
    ConfigDomainOMD,
    ConfigDomainSiteCertificate,
)
from cmk.gui.watolib.config_hostname import ConfigHostname
from cmk.gui.watolib.config_variable_groups import (
    ConfigVariableGroupDeveloperTools,
    ConfigVariableGroupSiteManagement,
    ConfigVariableGroupUserInterface,
    ConfigVariableGroupUserManagement,
    ConfigVariableGroupWATO,
)
from cmk.gui.watolib.global_settings import effective_value, load_configuration_settings
from cmk.gui.watolib.groups_io import (
    ContactGroupUsageFinderRegistry,
    load_contact_group_information,
)
from cmk.gui.watolib.host_rename import RenameHostInRuleValue, RenameHostInRuleValueRegistry
from cmk.gui.watolib.rulesets import Rule
from cmk.gui.watolib.rulespec_groups import (
    RulespecGroupAgent,
    RulespecGroupAgentSNMP,
    RulespecGroupDiscoveryCheckParameters,
    RulespecGroupHostsMonitoringRulesHostChecks,
    RulespecGroupHostsMonitoringRulesNotifications,
    RulespecGroupHostsMonitoringRulesVarious,
    RulespecGroupMonitoringAgentsGenericOptions,
    RulespecGroupMonitoringConfigurationNotifications,
    RulespecGroupMonitoringConfigurationServiceChecks,
    RulespecGroupMonitoringConfigurationVarious,
)
from cmk.gui.watolib.rulespecs import (
    BinaryHostRulespec,
    BinaryServiceRulespec,
    HostRulespec,
    rulespec_group_registry,
    rulespec_registry,
    RulespecGroup,
    RulespecSubGroup,
    ServiceRulespec,
)
from cmk.gui.watolib.timeperiods import TimeperiodSelection
from cmk.gui.watolib.translation import (
    HostnameTranslation,
    ServiceDescriptionTranslation,
)
from cmk.gui.watolib.users import form_spec_idle_timeout_duration
from cmk.gui.watolib.utils import site_neutral_path
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.ruleset_matcher.tags import TagGroup, TagGroupID, TagID
from cmk.rulesets.internal.form_specs import (
    DictionaryExtended,
    ListExtended,
    MultipleChoiceElementExtended,
    MultipleChoiceExtended,
    MultipleChoiceExtendedLayout,
    SingleChoiceElementExtended,
    SingleChoiceExtended,
)
from cmk.rulesets.v1 import form_specs as fs
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.web.utils import html
from cmk.web.utils.icons import IconNames
from cmk.web.utils.urls import makeuri_contextless

from ._check_plugin_selection import CheckPluginSelection
from ._group_selection import (
    ContactGroupSelection,
    HostGroupSelection,
    ServiceGroupSelection,
)
from ._http_proxy import http_proxy_input_form_spec


def register(
    edition: Edition,
    config_variable_registry: ConfigVariableRegistry,
    config_variable_group_registry: ConfigVariableGroupRegistry,
    contact_group_usage_finder_registry: ContactGroupUsageFinderRegistry,
    rename_host_in_rule_value_registry: RenameHostInRuleValueRegistry,
) -> None:
    config_variable_registry.register(ConfigVariableUITheme)
    config_variable_registry.register(ConfigVariableDefaultLanguage)
    config_variable_registry.register(ConfigVariableShowMoreMode)
    config_variable_registry.register(ConfigVariableDefaultMonitoringViews)
    config_variable_registry.register(ConfigVariableBulkDiscoveryDefaultSettings)
    config_variable_registry.register(ConfigVariableLogLevels(edition))
    config_variable_registry.register(ConfigVariableSlowViewsDurationThreshold)
    config_variable_registry.register(ConfigVariableDebug)
    config_variable_registry.register(ConfigVariableGUIProfile)
    config_variable_registry.register(ConfigVariableDebugLivestatusQueries)
    config_variable_registry.register(ConfigVariableSelectionLivetime)
    config_variable_registry.register(ConfigVariableShowLivestatusErrors)
    config_variable_registry.register(ConfigVariableEnableSounds)
    config_variable_registry.register(ConfigVariableSoftQueryLimit)
    config_variable_registry.register(ConfigVariableHardQueryLimit)
    config_variable_registry.register(ConfigVariableQuicksearchDropdownLimit)
    config_variable_registry.register(ConfigVariableQuicksearchSearchOrder)
    config_variable_registry.register(ConfigVariableExperimentalFeatures)
    config_variable_registry.register(ConfigVariableInjectJsProfiling)
    config_variable_registry.register(ConfigVariableProfilingOptions)
    config_variable_registry.register(ConfigVariableLoadFrontendVue)
    config_variable_registry.register(ConfigVariableTableRowLimit)
    config_variable_registry.register(ConfigVariableStartURL)
    config_variable_registry.register(ConfigVariablePageHeading)
    config_variable_registry.register(ConfigVariableBIDefaultLayout)
    config_variable_registry.register(ConfigVariablePagetitleDateFormat)
    config_variable_registry.register(ConfigVariableEscapePluginOutput)
    config_variable_registry.register(ConfigVariableDrawRuleIcon)
    config_variable_registry.register(ConfigVariableVirtualHostTrees)
    config_variable_registry.register(ConfigVariableRescheduleTimeout)
    config_variable_registry.register(ConfigVariableSidebarUpdateInterval)
    config_variable_registry.register(ConfigVariableSidebarNotifyInterval)
    config_variable_registry.register(ConfigVariableiAdHocDowntime)
    config_variable_registry.register(ConfigVariableAuthByHTTPHeader)
    config_variable_registry.register(EnableLoginViaGet)
    config_variable_registry.register(ConfigVariableStalenessThreshold)
    config_variable_registry.register(ConfigVariableLoginScreen)
    config_variable_registry.register(ConfigVariableUserLocalizations)
    config_variable_registry.register(ConfigVariableUserIconsAndActions)
    config_variable_registry.register(ConfigVariableCustomServiceAttributes)
    config_variable_registry.register(ConfigVariableUserDowntimeTimeranges)
    config_variable_registry.register(ConfigVariableBuiltinIconVisibility)
    config_variable_registry.register(ConfigVariableServiceViewGrouping)
    config_variable_registry.register(ConfigVariableAcknowledgeProblems)
    config_variable_registry.register(ConfigVariableDefaultTemperatureUnit)
    config_variable_registry.register(ConfigVariableTrustedCertificateAuthorities)
    config_variable_registry.register(ConfigVariableSiteSubjectAlternativeNames)
    config_variable_registry.register(ConfigVariableAgentControllerCertificates)
    config_variable_registry.register(RestAPIETagLocking)
    config_variable_registry.register(ConfigVariableWATOMaxSnapshots)
    config_variable_registry.register(ConfigVariableWATOActivateChangesCommentMode)
    config_variable_registry.register(ConfigVariableWATOActivationMethod)
    config_variable_registry.register(ConfigVariableWATOHideFilenames)
    config_variable_registry.register(ConfigVariableWATOHideHosttags)
    config_variable_registry.register(ConfigVariableWATOHideVarnames)
    config_variable_registry.register(ConfigVariableWATOUseGit)
    config_variable_registry.register(ConfigVariableWATOPrettyPrintConfig)
    config_variable_registry.register(ConfigVariableWATOHideFoldersWithoutReadPermissions)
    config_variable_registry.register(ConfigVariableWATOIconCategories)
    config_variable_group_registry.register(ConfigVariableGroupUserManagement)
    config_variable_registry.register(ConfigVariableDefaultDynamicVisualsPermission)
    config_variable_registry.register(ConfigVariableLogLogonFailures)
    config_variable_registry.register(ConfigVariableLockOnLogonFailures)
    config_variable_registry.register(ConfigVariableTimeoutOnLogonFailures)
    config_variable_registry.register(ConfigVariablePasswordPolicy)
    config_variable_registry.register(ConfigVariableSessionManagement)
    config_variable_registry.register(ConfigVariableSingleUserSession)
    config_variable_registry.register(ConfigVariableLDAPQuarantinePeriod)
    config_variable_registry.register(ConfigVariableDefaultUserProfile)
    config_variable_registry.register(ConfigVariableUserSecurityNotifications)
    config_variable_registry.register(ConfigVariableRequireTwoFactorAllUsers)
    contact_group_usage_finder_registry.register(
        find_usages_of_contact_group_in_default_user_profile
    )
    config_variable_group_registry.register(ConfigVariableGroupCheckExecution)
    config_variable_registry.register(ConfigVariableUseNewDescriptionsFor)
    config_variable_registry.register(ConfigVariableTCPConnectTimeout)
    config_variable_registry.register(ConfigVariableSimulationMode)
    config_variable_registry.register(ConfigVariableRestartLocking)
    config_variable_registry.register(ConfigVariableDelayPrecompile)
    config_variable_registry.register(ConfigVariableClusterMaxCachefileAge)
    config_variable_registry.register(ConfigVariablePiggybackMaxCachefileAge)
    config_variable_registry.register(ConfigVariableCheckMKPerfdataWithTimes)
    config_variable_registry.register(ConfigVariableUseDNSCache)
    config_variable_registry.register(ConfigVariableChooseSNMPBackend)
    config_variable_registry.register(ConfigVariableSNMPwalkDownloadTimeout)
    config_variable_registry.register(ConfigVariableHTTPProxies)
    config_variable_group_registry.register(ConfigVariableGroupServiceDiscovery)
    config_variable_registry.register(ConfigVariableInventoryCheckInterval)
    config_variable_registry.register(ConfigVariableInventoryCheckSeverity)
    config_variable_registry.register(ConfigVariableInventoryCheckAutotrigger)
    rulespec_group_registry.register(RulespecGroupAgentCMKAgent)
    rulespec_group_registry.register(RulespecGroupMonitoringConfigurationInventoryAndCMK)
    rulespec_group_registry.register(RulespecGroupAgentGeneralSettings)
    rulespec_registry.register(HostGroupsRulespec)
    rulespec_registry.register(ServiceGroupsRulespec)
    rulespec_registry.register(HostContactGroupsRulespec)
    rulespec_registry.register(ServiceContactgroups)
    rulespec_registry.register(ExtraServiceConfMaxCheckAttempts)
    rulespec_registry.register(ExtraServiceConfCheckInterval)
    rulespec_registry.register(ExtraServiceConfRetryInterval)
    rulespec_registry.register(ExtraServiceConfCheckPeriod)
    rulespec_registry.register(CheckPeriods)
    rulespec_registry.register(ExtraServiceConfProcessPerfData)
    rulespec_registry.register(ExtraServiceConfPassiveChecksEnabled)
    rulespec_registry.register(ExtraServiceConfActiveChecksEnabled)
    rulespec_registry.register(ExtraHostConfMaxCheckAttempts)
    rulespec_registry.register(ExtraHostConfCheckInterval)
    rulespec_registry.register(ExtraHostConfRetryInterval)
    rulespec_registry.register(ExtraHostConfCheckPeriod)
    rulespec_registry.register(HostCheckCommands(edition))
    rulespec_registry.register(ExtraHostConfNotificationsEnabled)
    rulespec_registry.register(ExtraServiceConfNotificationsEnabled)
    rulespec_registry.register(ExtraHostConfNotificationOptions)
    rulespec_registry.register(ExtraServiceConfNotificationOptions)
    rulespec_registry.register(ExtraHostConfNotificationPeriod)
    rulespec_registry.register(ExtraServiceConfNotificationPeriod)
    rulespec_registry.register(ExtraHostConfFirstNotificationDelay)
    rulespec_registry.register(ExtraServiceConfFirstNotificationDelay)
    rulespec_registry.register(ExtraHostConfNotificationInterval)
    rulespec_registry.register(ExtraServiceConfNotificationInterval)
    rulespec_registry.register(ExtraHostConfFlapDetectionEnabled)
    rulespec_registry.register(ExtraServiceConfFlapDetectionEnabled)
    rulespec_registry.register(OnlyHosts)
    rulespec_registry.register(IgnoredServices)
    rulespec_registry.register(IgnoredChecks)
    rulespec_registry.register(PeriodicDiscovery)
    rulespec_registry.register(CustomServiceAttributes)
    rulespec_registry.register(ClusteredServices)
    rulespec_registry.register(ClusteredServicesConfiguration)
    rulespec_registry.register(ClusteredServicesMapping)
    rulespec_registry.register(ServiceLabelRules)
    rulespec_registry.register(ServiceTagRules)
    rulespec_registry.register(ExtraHostConfServicePeriod)
    rulespec_registry.register(HostLabelRules)
    rulespec_registry.register(ExtraHostConfNotesUrl)
    rulespec_registry.register(ExtraServiceConfServicePeriod)
    rulespec_registry.register(ExtraServiceConfDisplayName)
    rulespec_registry.register(ExtraServiceConfNotesUrl)
    rulespec_registry.register(AutomaticHostRemoval(edition))
    rulespec_registry.register(ExtraHostConfIconImage)
    rulespec_registry.register(ExtraServiceConfIconImage)
    rulespec_registry.register(HostIconsAndActions)
    rulespec_registry.register(ServiceIconsAndActions)
    rulespec_registry.register(ExtraHostConfEscapePluginOutput)
    rulespec_registry.register(ExtraServiceConfEscapePluginOutput)
    rulespec_registry.register(DyndnsHosts)
    rulespec_registry.register(PrimaryAddressFamily)
    rulespec_registry.register(SnmpCommunities)
    rulespec_registry.register(ManagementBoardConfig)
    rulespec_registry.register(SnmpCharacterEncodings)
    rulespec_registry.register(BulkwalkHosts)
    rulespec_registry.register(ManagementBulkwalkHosts)
    rulespec_registry.register(SnmpBulkSize)
    rulespec_registry.register(SnmpWithoutSysDescr)
    rulespec_registry.register(Snmpv2CHosts)
    rulespec_registry.register(SnmpTiming)
    rulespec_registry.register(make_snmp_backend_hosts_rulespec(edition))
    rulespec_registry.register(UsewalkHosts)
    rulespec_registry.register(SnmpPorts)
    rulespec_registry.register(AgentPorts)
    rulespec_registry.register(TcpConnectTimeouts)
    rulespec_registry.register(EncryptionHandling)
    rulespec_registry.register(AgentEncryption)
    rulespec_registry.register(CheckMkExitStatus)
    rulespec_registry.register(CheckMkAgentTargetVersions)
    rulespec_registry.register(AgentConfigOnlyFrom)
    rulespec_registry.register(PiggybackTranslation)
    rulespec_registry.register(ServiceDescriptionTranslationRulespec)
    rulespec_registry.register(SnmpCheckInterval)
    rulespec_registry.register(SnmpExcludeSections)
    rulespec_registry.register(Snmpv3Contexts)
    rulespec_registry.register(PiggybackedHostFiles)

    rename_host_in_rule_value_registry.register(
        RenameHostInRuleValue(
            "clustered_services_configuration", _rename_host_in_clustered_services_configuration
        )
    )

    rename_host_in_rule_value_registry.register(
        RenameHostInRuleValue(
            "clustered_services_mapping", _rename_host_in_clustered_services_mapping
        )
    )


#   .--Global Settings-----------------------------------------------------.
#   |  ____ _       _           _   ____       _   _   _                   |
#   | / ___| | ___ | |__   __ _| | / ___|  ___| |_| |_(_)_ __   __ _ ___   |
#   || |  _| |/ _ \| '_ \ / _` | | \___ \ / _ \ __| __| | '_ \ / _` / __|  |
#   || |_| | | (_) | |_) | (_| | |  ___) |  __/ |_| |_| | | | | (_| \__ \  |
#   | \____|_|\___/|_.__/ \__,_|_| |____/ \___|\__|\__|_|_| |_|\__, |___/  |
#   |                                                          |___/       |
#   +----------------------------------------------------------------------+
#   | Global configuration settings for main.mk and multisite.mk           |
#   '----------------------------------------------------------------------'


def _fs_single_choice_elements[T](
    choices: Iterable[tuple[T, str]],
) -> list[SingleChoiceElementExtended[T]]:
    """Port of the choices of a DropdownChoice over a legacy (value, title) list.

    SingleChoiceElementExtended instead of SingleChoiceElement because the
    stored values are not restricted to Python identifiers (and are not even
    all strings)."""
    return [
        SingleChoiceElementExtended(
            name=name,
            title=Title(choice_title),  # astrein: disable=localization
        )
        for name, choice_title in choices
    ]


ConfigVariableUITheme = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="ui_theme",
    form_spec=lambda context: SingleChoiceExtended(  # noqa: ARG005
        title=Title("User interface theme"),
        help_text=Help("Change the default user interface theme of your Checkmk installation"),
        elements=_fs_single_choice_elements(theme_choices()),
        prefill=fs.DefaultValue("modern-dark"),
    ),
)

ConfigVariableDefaultLanguage = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="default_language",
    form_spec=lambda context: SingleChoiceExtended(  # noqa: ARG005
        title=Title("Default language"),
        elements=_fs_single_choice_elements(get_languages()),
        prefill=fs.DefaultValue("en"),
    ),
    in_global_settings=False,
)

ConfigVariableShowMoreMode = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="show_mode",
    form_spec=lambda context: SingleChoiceExtended(  # noqa: ARG005
        title=Title("Show more / Show less"),
        help_text=Help(
            "In some places like e.g. the main menu Checkmk divides "
            "features, filters, input fields etc. in two categories, showing "
            "more or less entries. With this option you can set a default "
            "mode for unvisited menus. Alternatively, you can enforce to "
            "show more, so that the round button with the three dots is not "
            "shown at all."
        ),
        elements=_fs_single_choice_elements(show_mode_choices()),
        prefill=fs.DefaultValue("default_show_less"),
    ),
)

ConfigVariableDefaultMonitoringViews = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="default_monitoring_views",
    form_spec=lambda context: SingleChoiceExtended(  # noqa: ARG005
        title=Title("Default monitoring views"),
        help_text=Help(
            "Choose whether the classic or the new monitoring views introduced in Checkmk 3.0 "
            "are used by default on this site. For views that are already available in a new "
            "version, the setting determines which variant is opened from the Monitor menu, the "
            "Views snap-in, the tactical overview, the host breadcrumb, the global search and "
            "the drill-down links of dashboard widgets."
        ),
        elements=[
            SingleChoiceElementExtended(name="new", title=Title("Views")),
            SingleChoiceElementExtended(name="classic", title=Title("Classic views")),
        ],
        prefill=fs.DefaultValue("new"),
    ),
)

ConfigVariableBulkDiscoveryDefaultSettings = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="bulk_discovery_default_settings",
    form_spec=lambda context: fs_bulk_discovery(),  # noqa: ARG005
)


def _slow_view_logging_help() -> Help:
    return Help(
        "Some built-in or own views may take longer time than expected. In order to"
        " detect slow views you have to set"
        "<ul>"
        "<li>the log level to <b>DEBUG</b> at"
        " <b>Setup > General > Global settings > User interface > Log levels > Slow views</b>,</li>"
        "<li>a threshold (in seconds) at"
        " <b>Setup > General > Global settings > User interface > Threshold for slow views</b>.</li>"
        "</ul>"
        "The logging is disabled by default. The default threshold is set to 60 seconds."
        " If enabled one log entry per view rendering that exceeds the configured threshold"
        " is logged to <b>var/log/web.log</b>."
    )


def _migrate_log_levels(params: dict[str, int]) -> dict[str, int]:
    # CMK-36979 (2.5 -> 3.0): the automations logger was renamed to match the
    # backend logger name.
    if "cmk.web.automations" in params:
        params.setdefault("cmk.automations", params.pop("cmk.web.automations"))
    return params


def _form_spec_log_levels(edition: Edition, context: GlobalSettingsContext) -> DictionaryExtended:
    # DictionaryExtended instead of fs.Dictionary because the logger names are
    # not valid Python identifiers ("cmk.web.auth").
    elements = _web_log_level_elements(edition)
    return DictionaryExtended(
        title=Title("Logging"),
        help_text=Help(
            "This setting decides which types of messages to log into the web log <tt>%(log_file)s</tt>."
        )
        % {"log_file": str(context.site_neutral_log_dir / "web.log")},
        elements=elements,
        # default value of log_levels defines all keys indepentend of edition,
        # but also think of edition up/down grades!
        ignored_elements=tuple(
            level_id
            for level_id in _web_log_level_elements(edition, include_other_editions=True)
            if level_id not in elements
        ),
        migrate=_migrate_log_levels,  # type: ignore[arg-type]
    )


def ConfigVariableLogLevels(edition: Edition) -> ConfigVariable:
    return ConfigVariable(
        group=ConfigVariableGroupUserInterface,
        primary_domain=ConfigDomainGUI,
        ident="log_levels",
        form_spec=lambda context: _form_spec_log_levels(edition, context),
    )


def _web_log_level_elements(
    edition: Edition, *, include_other_editions: bool = False
) -> dict[str, fs.DictElement[int]]:
    loggers: list[tuple[str, Title, Help]] = [
        (
            "cmk.web",
            Title("Web"),
            Help(
                "The log level for all log entries not assigned to the other "
                "log categories on this page."
            ),
        ),
        (
            "cmk.web.auth",
            Title("Authentication"),
            Help("The log level for user authentication related log entries."),
        ),
        ("cmk.web.ldap", Title("LDAP"), Help("The log level for LDAP related log entries.")),
        (
            "cmk.web.bi.compilation",
            Title("BI compilation"),
            Help(
                "If this option is enabled, Checkmk BI will create a log with details "
                "about compiling BI aggregations. This includes statistics and "
                "details for each executed compilation."
            ),
        ),
        (
            "cmk.automations",
            Title("Automation calls"),
            Help(
                "Communication between different components of Checkmk (e.g. GUI and check engine) "
                "will be logged in this log level."
            ),
        ),
        (
            "cmk.web.ui-job-scheduler",
            Title("Job scheduler"),
            Help(
                "The job scheduler manages regularly running tasks and the execution of "
                "background jobs. Log entries of this component are written to <tt>%(log_file)s</tt>."
            )
            % {
                "log_file": str(
                    site_neutral_path(
                        cmk.utils.paths.log_dir / "ui-job-scheduler/ui-job-scheduler.log"
                    )
                )
            },
        ),
        (
            "cmk.web.background-job",
            Title("Background jobs"),
            Help(
                "Some long running tasks are executed as executed in so called background jobs. You "
                "can use this log level to individually enable more detailed logging for the "
                "background jobs."
            ),
        ),
        (
            "cmk.web.slow-views",
            Title("Slow views"),
            _slow_view_logging_help(),
        ),
        (
            "cmk.web.automatic_host_removal",
            Title("Automatic host removal"),
            Help("Log the automatic host removal process."),
        ),
        (
            "cmk.web.host_relations",
            Title("Host relations"),
            Help(
                "Log which relations between hosts were dropped when activating changes and "
                "why, plus a summary of what the activation exported."
            ),
        ),
    ]

    if include_other_editions or edition is not Edition.COMMUNITY:
        loggers.extend(
            [
                (
                    "cmk.web.agent_registration",
                    Title("Agent registration"),
                    Help(
                        "Log the agent registration process of incoming requests"
                        " by the Checkmk Agent Controller registration command."
                    ),
                ),
                (
                    "cmk.web.saml2",
                    Title("SAML"),
                    Help("The log level for SAML 2.0 related log entries."),
                ),
            ]
        )

    return {
        level_id: fs.DictElement(
            required=True,
            parameter_form=LogLevelChoice(title=title, help_text=help_text),
        )
        for level_id, title, help_text in loggers
    }


ConfigVariableSlowViewsDurationThreshold = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="slow_views_duration_threshold",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Threshold for slow views"),
        # title=_("Create a log entry for all view calls taking longer than"),
        unit_symbol="Seconds",
        help_text=_slow_view_logging_help(),
    ),
)

ConfigVariableDebug = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="debug",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Debug mode"),
        label=Label("enable debug mode"),
        help_text=Help(
            "When the graphical user interface (GUI) is running in debug mode, internal Python error messages "
            "are being displayed and various debug information in other places is "
            "also available."
        ),
    ),
)


def _form_spec_profile(context: GlobalSettingsContext) -> SingleChoiceExtended[bool | str]:
    return SingleChoiceExtended[bool | str](
        title=Title("Profile requests"),
        help_text=Help(
            "It is possible to profile the rendering process of graphical user interface (GUI) pages. This "
            "is done using the Python module cProfile. When profiling is performed, "
            "each request's cProfile output is stored as a <tt>.profile</tt> file plus a "
            "<tt>.json</tt> metadata sidecar in <tt>%(profiles_dir)s</tt>; flamegraphs are rendered on "
            "demand in the GUI. "
            "You can view stored profiles and flamegraphs under "
            "<b>Setup > Maintenance > Performance profiles</b>. "
            "Retention is controlled by the <b>Profiling options</b> setting in Developer Tools. "
            "Profiles are also included in Support Diagnostics dumps when the "
            "Performance Profiles option is selected. "
            "In addition, the profile of the latest request is written to "
            "<tt>%(var_dir)s/multisite.profile</tt>. "
            "When enabled by request, the profiling mode is enabled by providing the HTTP "
            "variable <tt>_profile</tt> in the query parameters."
        )
        % {
            "profiles_dir": str(context.site_neutral_var_dir / "profiles"),
            "var_dir": str(context.site_neutral_var_dir),
        },
        elements=[
            SingleChoiceElementExtended(name=False, title=Title("Disable profiling")),
            SingleChoiceElementExtended(
                name="enable_by_var", title=Title("Enable profiling by request")
            ),
            SingleChoiceElementExtended(
                name=True, title=Title("Enable profiling for all requests")
            ),
        ],
        prefill=fs.DefaultValue(False),
    )


ConfigVariableGUIProfile = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="profile",
    form_spec=_form_spec_profile,
)

ConfigVariableDebugLivestatusQueries = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="debug_livestatus_queries",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Debug Livestatus queries"),
        label=Label("enable debug of Livestatus queries"),
        help_text=Help(
            "With this option turned on all Livestatus queries made by "
            "the GUI in order to render views are being displayed."
        ),
    ),
)

ConfigVariableSelectionLivetime = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="selection_livetime",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Checkbox selection livetime"),
        help_text=Help(
            "This option defines the maximum age of unmodified checkbox selections stored for users. "
            "If a user modifies the selection in a view, these selections are persisted for the currently "
            "open view. When a view is re-opened a new selection is used. The old one remains on the "
            "server until the livetime is exceeded."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableShowLivestatusErrors = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="show_livestatus_errors",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Show MK Livestatus error messages"),
        label=Label("show errors"),
        help_text=Help(
            "This option controls whether error messages from unreachable sites are shown in the output of "
            "views. Those error messages shall alert you that not all data from all sites has been shown. "
            "Other people - however - find those messages distracting. "
        ),
    ),
)

ConfigVariableEnableSounds = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="enable_sounds",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Sounds in views"),
        label=Label("Sounds"),
        help_text=Help(
            "If sounds are enabled, then the user will be alarmed by problems shown "
            "in a graphical user interface (GUI) status view if that view has been configured for sounds. "
            "From the views shipped with the GUI all problem views have sounds "
            "enabled."
        ),
    ),
)

ConfigVariableSoftQueryLimit = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="soft_query_limit",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Soft query limit"),
        help_text=Help(
            "Whenever the number of returned datasets of a view would exceed this "
            "limit, a warning is being displayed and no further data is being shown. "
            "A normal user can override this limit with one mouse click."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableHardQueryLimit = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="hard_query_limit",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Hard query limit"),
        help_text=Help(
            "Whenever the number of returned datasets of a view would exceed this "
            "limit, an error message is shown. The normal user cannot override "
            "the hard limit. The purpose of the hard limit is to secure the server "
            "against useless queries with huge result sets."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableQuicksearchDropdownLimit = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="quicksearch_dropdown_limit",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Number of elements to show in quick search"),
        help_text=Help(
            "When typing a texts in the quick search snap-in, a drop-down will "
            "appear listing all matching host names containing that text. "
            "That list is limited in size so that the drop-down will not get "
            "too large when you have a huge number of lists. "
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableQuicksearchSearchOrder = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="quicksearch_search_order",
    form_spec=lambda context: ListExtended(  # noqa: ARG005
        element_template=FSTuple(
            elements=[
                SingleChoiceExtended(
                    title=Title("Search filter"),
                    elements=[
                        SingleChoiceElementExtended(
                            name="menu", title=Title("Monitor menu entries")
                        ),
                        SingleChoiceElementExtended(name="h", title=Title("Host name")),
                        SingleChoiceElementExtended(name="al", title=Title("Host alias")),
                        SingleChoiceElementExtended(name="ad", title=Title("Host address")),
                        SingleChoiceElementExtended(name="tg", title=Title("Host tag")),
                        SingleChoiceElementExtended(name="hg", title=Title("Host group")),
                        SingleChoiceElementExtended(name="sg", title=Title("Service group")),
                        SingleChoiceElementExtended(name="s", title=Title("Service name")),
                        SingleChoiceElementExtended(name="st", title=Title("Service state")),
                    ],
                    prefill=fs.DefaultValue("menu"),
                ),
                SingleChoiceExtended(
                    title=Title("Match behavior"),
                    elements=[
                        SingleChoiceElementExtended(
                            name="continue", title=Title("Continue search")
                        ),
                        SingleChoiceElementExtended(
                            name="finished",
                            title=Title(
                                "Search finished: Also show all results of previous filters"
                            ),
                        ),
                        SingleChoiceElementExtended(
                            name="finished_distinct",
                            title=Title("Search finished: Only show results of this filter"),
                        ),
                    ],
                    prefill=fs.DefaultValue("continue"),
                ),
            ],
        ),
        title=Title("Quick search search order"),
        add_element_label=Label("Add search filter"),
        prefill=fs.DefaultValue([]),
    ),
)

ConfigVariableExperimentalFeatures = ConfigVariable(
    group=ConfigVariableGroupDeveloperTools,
    primary_domain=ConfigDomainGUI,
    ident="vue_experimental_features",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Vue experimental features"),
        help_text=Help("These settings only affect features that are currently under development."),
        elements={
            "rule_render_mode": fs.DictElement(
                required=True,
                parameter_form=SingleChoiceExtended[str](
                    title=Title("Rule rendering mode"),
                    help_text=Help(
                        "Enable experimental rendering modes for form specs. Keep in mind that "
                        "some form specs are always rendered in the frontend, regardless "
                        "of this setting."
                    ),
                    elements=[
                        SingleChoiceElementExtended(
                            name="frontend", title=Title("Frontend (vue rendering)")
                        ),
                        SingleChoiceElementExtended(
                            name="backend", title=Title("Backend (legacy rendering)")
                        ),
                    ],
                    prefill=fs.DefaultValue("frontend"),
                ),
            ),
        },
    ),
)

ConfigVariableInjectJsProfiling = ConfigVariable(
    group=ConfigVariableGroupDeveloperTools,
    primary_domain=ConfigDomainGUI,
    ident="inject_js_profiling_code",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Inject JavaScript profiling code"),
    ),
)

ConfigVariableProfilingOptions = ConfigVariable(
    group=ConfigVariableGroupDeveloperTools,
    primary_domain=ConfigDomainGUI,
    ident="profiling_options",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Performance profiles"),
        help_text=Help(
            "Controls the performance-profile feature. When enabled, profiled GUI "
            "requests and <tt>cmk --profile</tt> runs are stored under "
            "<tt>var/check_mk/profiles</tt> and the <b>Setup > Maintenance > "
            "Performance profiles</b> page becomes available with an interactive "
            "flamegraph viewer. "
            "<br><br>"
            "Note: the upload endpoint deserialises user-supplied cProfile bytes "
            "and is therefore restricted to administrators. Disable the feature "
            "on hardened deployments if untrusted admin sessions are a concern."
        ),
        elements={
            "enabled": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title("Enable performance profiles"),
                    label=Label("Show the Performance profiles page and record profiled requests"),
                ),
            ),
            "max_count": fs.DictElement(
                required=True,
                parameter_form=fs.Integer(
                    title=Title("Maximum number of stored profiles"),
                    help_text=Help(
                        "When a new profile is saved and this count is exceeded, the "
                        "oldest profiles are removed first."
                    ),
                    prefill=fs.DefaultValue(100),
                    custom_validate=[fs.validators.NumberInRange(min_value=1)],
                ),
            ),
            "max_age_days": fs.DictElement(
                parameter_form=fs.Integer(
                    title=Title("Maximum age of stored profiles"),
                    help_text=Help(
                        "Profiles older than this are discarded on the next save or "
                        "housekeeping run. Leave unset to keep profiles indefinitely "
                        "(count-based cap still applies)."
                    ),
                    unit_symbol="days",
                    prefill=fs.DefaultValue(1),
                    custom_validate=[fs.validators.NumberInRange(min_value=1)],
                ),
            ),
        },
    ),
)

ConfigVariableLoadFrontendVue = ConfigVariable(
    group=ConfigVariableGroupDeveloperTools,
    primary_domain=ConfigDomainGUI,
    ident="load_frontend_vue",
    form_spec=lambda context: SingleChoiceExtended[str](  # noqa: ARG005
        title=Title("Inject frontend_vue files via vite client"),
        help_text=Help(
            "If you change this to 'inject' and there is no vite dev server running "
            "you may not be able to deactivate this option via UI, so be careful!"
        ),
        elements=[
            SingleChoiceElementExtended(
                name="static_files", title=Title("Load JavaScript from shipped, static files")
            ),
            SingleChoiceElementExtended(
                name="inject", title=Title("Inject vite client to enable auto hot reloading")
            ),
        ],
        prefill=fs.DefaultValue("static_files"),
    ),
)

ConfigVariableTableRowLimit = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="table_row_limit",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Limit the number of rows shown in tables"),
        help_text=Help(
            "Several pages which use tables to show data in rows, like the "
            '"Users" configuration page, can be configured to show '
            "only a limited number of rows when accessing the pages."
        ),
        unit_symbol="rows",
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
        prefill=fs.DefaultValue(100),
    ),
)

ConfigVariableStartURL = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="start_url",
    form_spec=lambda context: fs.String(  # noqa: ARG005
        title=Title("Start URL"),
        help_text=Help(
            "When you point your browser to the Checkmk GUI, usually the dashboard "
            "is shown. You can replace this with any other "
            "URL you like here."
        ),
        field_size=fs.FieldSize.LARGE,
        custom_validate=[
            create_validation_error_for_mk_user_error(lambda value: validate_start_url(value, "")),
        ],
    ),
)

ConfigVariablePageHeading = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="page_heading",
    form_spec=lambda context: fs.String(  # noqa: ARG005
        title=Title("Page title"),
        # astrein: disable=localization-named-placeholder
        help_text=Help(
            "This title will be displayed in your browser's title bar or tab. You can use "
            "a <tt>%s</tt> to insert the alias of your monitoring site to the title."
        ),
        field_size=fs.FieldSize.LARGE,
    ),
)

ConfigVariableBIDefaultLayout = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="default_bi_layout",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Default BI visualization settings"),
        elements={
            "node_style": fs.DictElement(
                required=True,
                parameter_form=SingleChoiceExtended(
                    title=Title("Default layout"),
                    help_text=Help(
                        "Specifies the default layout to be used when an aggregation "
                        "has no explicit layout assigned"
                    ),
                    elements=[
                        SingleChoiceElementExtended(
                            name="builtin_force", title=Title("Force layout")
                        ),
                        SingleChoiceElementExtended(
                            name="builtin_hierarchy", title=Title("Hierarchical layout")
                        ),
                        SingleChoiceElementExtended(
                            name="builtin_radial", title=Title("Radial layout")
                        ),
                    ],
                    prefill=fs.DefaultValue("builtin_force"),
                ),
            ),
            "line_style": fs.DictElement(
                required=True,
                parameter_form=SingleChoiceExtended(
                    title=Title("Default line style"),
                    help_text=Help("Specifies the default line style"),
                    elements=[
                        SingleChoiceElementExtended(name="round", title=Title("Round")),
                        SingleChoiceElementExtended(name="straight", title=Title("Straight")),
                        SingleChoiceElementExtended(name="elbow", title=Title("Elbow")),
                    ],
                    prefill=fs.DefaultValue("round"),
                ),
            ),
        },
    ),
)


ConfigVariablePagetitleDateFormat = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="pagetitle_date_format",
    form_spec=lambda context: SingleChoiceExtended[str | None](  # noqa: ARG005
        title=Title("Date format for page titles"),
        help_text=Help(
            "When enabled, the headline of each page also displays the date in addition the time."
        ),
        elements=[
            SingleChoiceElementExtended(name=None, title=Title("Do not display a date")),
            SingleChoiceElementExtended(name="yyyy-mm-dd", title=Title("YYYY-MM-DD")),
            SingleChoiceElementExtended(name="dd.mm.yyyy", title=Title("DD.MM.YYYY")),
        ],
        prefill=fs.DefaultValue(None),
    ),
)

ConfigVariableEscapePluginOutput = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="escape_plugin_output",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Escape HTML in service output (dangerous to deactivate - read help)"),
        help_text=Help(
            "By default, for security reasons, the GUI does not interpret any HTML "
            "code received from external sources, like service output or log messages. "
            "If you are really sure what you are doing and need to have HTML codes, like "
            "links rendered, disable this option. Be aware, you might open the way "
            "for several injection attacks. "
        )
        + Help(
            "Instead of disabling this option globally, it is highly recommended to "
            "disable the escaping selectively for individual hosts and services with "
            'the rule sets "Escape HTML in host output" and "Escape HTML in '
            'service output". The rule sets have the additional advantage that the '
            "configured value is accessible in the notification context."
        ),
        label=Label("Prevent loading HTML from service output or log messages"),
    ),
)

ConfigVariableDrawRuleIcon = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="multisite_draw_ruleicon",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Show icon linking to Setup parameter editor for services"),
        label=Label("Show Setup icon"),
        help_text=Help(
            "When enabled, a rule editor icon is displayed for each "
            "service in the graphical user interface (GUI) views. It is only displayed if the user "
            "does have the permission to edit rules."
        ),
    ),
)

ConfigVariableVirtualHostTrees = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="virtual_host_trees",
    form_spec=lambda context: fs.List(  # noqa: ARG005
        element_template=fs.Dictionary(
            elements={
                "id": fs.DictElement(
                    required=True,
                    parameter_form=fs.String(
                        title=Title("ID"),
                        custom_validate=id_validators(),
                    ),
                ),
                "title": fs.DictElement(
                    required=True,
                    parameter_form=fs.String(
                        title=Title("Title of the tree"),
                        custom_validate=[fs.validators.LengthInRange(min_value=1)],
                    ),
                ),
                "exclude_empty_tag_choices": fs.DictElement(
                    required=True,
                    parameter_form=fs.BooleanChoice(
                        title=Title("Exclude empty tag choices"),
                        prefill=fs.DefaultValue(False),
                    ),
                ),
                "tree_spec": fs.DictElement(
                    required=True,
                    parameter_form=ListExtended(
                        element_template=SingleChoiceExtended[str](
                            elements=lambda: [
                                SingleChoiceElementExtended(
                                    name=name,
                                    # astrein: disable=localization
                                    title=Title(choice_title),
                                )
                                for name, choice_title in _virtual_host_tree_choices()
                            ],
                        ),
                        title=Title("Tree levels"),
                        custom_validate=[fs.validators.LengthInRange(min_value=1)],
                        prefill=fs.DefaultValue([]),
                    ),
                ),
            },
        ),
        add_element_label=Label("Create new virtual host tree configuration"),
        title=Title("Virtual host trees"),
        help_text=Help(
            "Here, you can define tree configurations for the snap-in <i>Virtual Host-Trees</i>. "
            "These trees organize your hosts based on their values in certain host tag groups. "
            "Each host tag group you select will create one level in the tree."
        ),
        custom_validate=[
            create_validation_error_for_mk_user_error(
                lambda value: _validate_virtual_host_trees(value, "")
            ),
        ],
        editable_order=False,
    ),
)


def _virtual_host_tree_choices() -> list[tuple[str, str]]:
    return (
        _wato_host_tag_group_choices()
        + [("foldertree:", _("Folder tree"))]
        + [("folder:%d" % l, _("Folder level %(l)d") % {"l": l}) for l in range(1, 7)]
    )


def _wato_host_tag_group_choices() -> list[tuple[TagGroupID, str]]:
    # We add to the choices:
    # 1. All host tag groups with their id
    # 2. All *topics* that:
    #  - consist only of checkbox tags
    #  - contain at least two entries
    choices: list[tuple[TagGroupID, str]] = []
    by_topic: dict[str, list[TagGroup]] = {}
    for tag_group in active_config.tags.tag_groups:
        choices.append((tag_group.id, tag_group.title))
        by_topic.setdefault(tag_group.topic or _("Tags"), []).append(tag_group)

    # Now search for checkbox-only-topics
    for topic, tag_groups in by_topic.items():
        for tag_group in tag_groups:
            if len(tag_group.tags) != 1:
                break
        else:
            if len(tag_groups) > 1:
                choices.append(
                    (
                        TagGroupID("topic:" + topic),
                        _("Topic") + ": " + topic,
                    )
                )

    return choices


def _validate_virtual_host_trees(value: Any, varprefix: str) -> None:
    tree_ids = set()
    for tree in value:
        if tree["id"] in tree_ids:
            raise MKUserError(varprefix, _("The ID needs to be unique."))
        tree_ids.add(tree["id"])

        # Validate that each element is selected once
        seen = set()
        for element in tree["tree_spec"]:
            if element in seen:
                raise MKUserError(
                    varprefix,
                    _(
                        "Found '%(element)s' a second time in tree '%(tree_id)s'. Each element can only be "
                        "chosen once."
                    )
                    % {"element": element, "tree_id": tree["id"]},
                )

            seen.add(element)


ConfigVariableRescheduleTimeout = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="reschedule_timeout",
    form_spec=lambda context: fs.Float(  # noqa: ARG005
        title=Title("Timeout for rescheduling checks in graphical user interface (GUI)"),
        help_text=Help(
            'When you reschedule a check by clicking on the "arrow"-icon '
            "then the graphical user interface (GUI) will use this number of seconds as a timeout. If the "
            "monitoring core has not executed the check within this time, an error "
            "will be displayed and the page will not be reloaded."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1.0)],
        unit_symbol="sec",
    ),
)

ConfigVariableSidebarUpdateInterval = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="sidebar_update_interval",
    form_spec=lambda context: fs.Float(  # noqa: ARG005
        title=Title("Interval of sidebar status updates"),
        help_text=Help(
            "The information provided by the sidebar snap-ins is refreshed in a regular "
            "interval. You can change the refresh interval to fit your needs here. This "
            "value means that all snap-ins which request a regular refresh are updated "
            "in this interval."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=10.0)],
        unit_symbol="sec",
    ),
)

ConfigVariableSidebarNotifyInterval = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="sidebar_notify_interval",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=fs.Float(
            custom_validate=[fs.validators.NumberInRange(min_value=10.0)],
            unit_symbol="sec",
            prefill=fs.DefaultValue(10.0),
        ),
        title=Title("Interval of sidebar pop-up notification updates"),
        help_text=Help(
            "The sidebar can be configured to regularly check for pending pop-up notifications. "
            "This is disabled by default."
        ),
        none_label=Label("(disabled)"),
    ),
)

ConfigVariableiAdHocDowntime = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="adhoc_downtime",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=fs.Dictionary(
            elements={
                "duration": fs.DictElement(
                    required=True,
                    parameter_form=fs.Integer(
                        title=Title("Duration"),
                        help_text=Help("The duration in minutes of the ad hoc downtime."),
                        custom_validate=[fs.validators.NumberInRange(min_value=1)],
                        unit_symbol="minutes",
                        prefill=fs.DefaultValue(60),
                    ),
                ),
                "comment": fs.DictElement(
                    required=True,
                    parameter_form=fs.String(
                        title=Title("Ad hoc comment"),
                        help_text=Help(
                            "The comment which is automatically sent with an ad hoc downtime"
                        ),
                        field_size=fs.FieldSize.LARGE,
                        custom_validate=[fs.validators.LengthInRange(min_value=1)],
                    ),
                ),
            },
        ),
        title=Title("Ad hoc downtime"),
        label=Label("Enable ad hoc downtime"),
        help_text=Help(
            "This setting allows to set an ad hoc downtime comment and its duration. "
            "When enabled a new button <i>Ad hoc downtime for __ minutes</i> will "
            "be available in the command form."
        ),
    ),
)

ConfigVariableAuthByHTTPHeader = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="auth_by_http_header",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=fs.String(
            label=Label("HTTP request header variable"),
            help_text=Help(
                "Configure the name of the HTTP request header variable to read "
                "from the incoming HTTP requests"
            ),
            prefill=fs.DefaultValue("X-Remote-User"),
            custom_validate=[
                fs.validators.MatchRegex(
                    regex="^[A-Za-z0-9-]+$",
                    error_msg=Message("Only A-Z, a-z, 0-9 and minus (-) are allowed."),
                ),
            ],
        ),
        title=Title("Authenticate users by incoming HTTP requests"),
        label=Label(
            "Activate HTTP header authentication (Warning: only activate "
            "in trusted environments, see help for details)"
        ),
        help_text=Help(
            "If this option is enabled, the GUI reads the configured HTTP header "
            "variable from the incoming HTTP request and simply takes the string "
            "in this variable as name of the authenticated user. "
            "Be warned: Only allow access from trusted IP addresses "
            "(Apache <tt>Allow from</tt>), like proxy "
            "servers, to this web page. A user with access to this page could simply fake "
            "the authentication information. This option can be useful to "
            "realize authentication in reverse proxy environments. As of version 1.6 and "
            "on all platforms using Apache 2.4+ only A-Z, a-z, 0-9 and minus (-) are "
            "to be used for the variable name."
        ),
        none_label=Label("Don't use HTTP header authentication"),
        # We accidentally used False instead of None in the past.
        migrate=lambda x: None if x is False else x,
    ),
)

EnableLoginViaGet = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="enable_login_via_get",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Login via GET requests"),
        help_text=Help(
            "Using the GET method to authenticate against login.py "
            "leaks user credentials in the Apache logs (see more details "
            "in our Werk 14261). We disable logging in via this method "
            "by default. Use this property to enable logging in via the "
            "GET method for all users."
        ),
    ),
)

ConfigVariableStalenessThreshold = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="staleness_threshold",
    form_spec=lambda context: fs.Float(  # noqa: ARG005
        title=Title("Staleness value to mark hosts / services stale"),
        help_text=Help(
            "The staleness value of a host / service is calculated by measuring the "
            "configured check intervals a check result is old. A value of 1.5 means the "
            "current check result has been gathered one and a half check intervals of an object. "
            "This would mean 90 seconds in case of a check which is checked each 60 seconds."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)


def _fs_fixed_true(
    title: Title, label: Label, help_text: Help | None = None
) -> TransformDataForLegacyFormatOrRecomposeFunction:
    """Port of FixedValue(value=True).

    The FixedValue visitor ignores the incoming value, so a stored value other
    than True would silently be accepted. The wrapping transform restores the
    valuespec behaviour of rejecting it."""

    def from_disk(value: object) -> bool:
        if value is not True:
            raise ValueError(f"Expected True, got {value!r}")
        return value

    return TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=fs.FixedValue(value=True, title=title, label=label, help_text=help_text),
        from_disk=from_disk,
        to_disk=lambda value: value,
    )


ConfigVariableLoginScreen = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="login_screen",
    form_spec=lambda context: DictionaryExtended(  # noqa: ARG005
        title=Title("Customize login screen"),
        elements={
            "hide_version": fs.DictElement(
                parameter_form=_fs_fixed_true(
                    title=Title("Hide Checkmk version"),
                    label=Label("Hide the Checkmk version from the login box"),
                ),
            ),
            "login_message": fs.DictElement(
                parameter_form=fs.String(
                    title=Title("Show a login message"),
                    help_text=Help(
                        "You may use this option to give your users an informational text before logging in."
                    ),
                    field_size=fs.FieldSize.LARGE,
                ),
            ),
            "footer_links": fs.DictElement(
                parameter_form=fs.List(
                    element_template=FSTuple(
                        layout="horizontal",
                        elements=[
                            fs.String(title=Title("Title")),
                            fs.String(title=Title("URL"), field_size=fs.FieldSize.LARGE),
                            SingleChoiceExtended(
                                title=Title("Open in"),
                                elements=[
                                    SingleChoiceElementExtended(
                                        name="_blank", title=Title("Load in a new window / tab")
                                    ),
                                    SingleChoiceElementExtended(
                                        name="_top", title=Title("Load in current window / tab")
                                    ),
                                ],
                                prefill=fs.DefaultValue("_blank"),
                            ),
                        ],
                    ),
                    title=Title("Custom footer links"),
                ),
            ),
        },
    ),
)


def _fs_keyed_by_first_tuple_element(
    wrapped_form_spec: fs.List[tuple[object, ...]],
) -> TransformDataForLegacyFormatOrRecomposeFunction:
    """Port of Transform(to_valuespec=sorted(d.items()), from_valuespec=dict).

    The stored value is a mapping, the form works on a sorted list of
    (key, value) tuples. A stored value that is not a mapping is rejected,
    the form then shows the invalid value instead of the converted one."""

    def from_disk(value: object) -> list[tuple[object, ...]]:
        if not isinstance(value, dict):
            raise ValueError(f"Expected a mapping, got {value!r}")
        return sorted(value.items())

    def to_disk(value: object) -> dict[object, object]:
        if not isinstance(value, list):
            raise ValueError(f"Expected a list, got {value!r}")
        return dict(value)

    return TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=wrapped_form_spec,
        from_disk=from_disk,
        to_disk=to_disk,
    )


def _user_localizations_from_disk(value: object) -> list[dict[str, object]]:
    if not isinstance(value, dict):
        raise ValueError(f"Expected a mapping, got {value!r}")
    return [
        {"original": original, "translation": translation}
        for original, translation in sorted(value.items())
    ]


def _user_localizations_to_disk(value: object) -> dict[object, object]:
    if not isinstance(value, list):
        raise ValueError(f"Expected a list, got {value!r}")
    return {entry["original"]: entry["translation"] for entry in value}


def _drop_unavailable_localizations(value: object) -> Mapping[str, object]:
    # user_localizations is based on the currently installed languages.
    # if a language gets removed, an unknown dictionary key will remain
    # and saving is no longer possible. so let's cleanup unknown languages.
    assert isinstance(value, dict)
    available = {language for language, _alias in get_languages()}
    return {
        language: translation for language, translation in value.items() if language in available
    }


ConfigVariableUserLocalizations = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="user_localizations",
    form_spec=lambda context: TransformDataForLegacyFormatOrRecomposeFunction(  # noqa: ARG005
        from_disk=_user_localizations_from_disk,
        to_disk=_user_localizations_to_disk,
        wrapped_form_spec=fs.List[Mapping[str, object]](
            element_template=fs.Dictionary(
                elements={
                    "original": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(title=Title("Original Text")),
                    ),
                    "translation": fs.DictElement(
                        required=True,
                        # DictionaryExtended because language codes are not
                        # guaranteed to be valid Python identifiers.
                        parameter_form=DictionaryExtended(
                            title=Title("Translations"),
                            elements={
                                language: fs.DictElement(
                                    parameter_form=fs.String(
                                        # astrein: disable=localization
                                        title=Title(alias),
                                    ),
                                )
                                for language, alias in get_languages()
                            },
                            migrate=_drop_unavailable_localizations,
                        ),
                    ),
                },
            ),
            title=Title("Custom localizations"),
            editable_order=False,
        ),
    ),
)


def _user_icons_and_actions_from_disk(value: object) -> list[dict[str, object]]:
    if not isinstance(value, dict):
        raise ValueError(f"Expected a mapping, got {value!r}")
    if not all(isinstance(action, dict) and "id" not in action for action in value.values()):
        raise ValueError(f"Expected a mapping of actions without an ID key, got {value!r}")
    return [{"id": ident, **action} for ident, action in sorted(value.items())]


def _user_icons_and_actions_to_disk(value: object) -> dict[object, object]:
    if not isinstance(value, list):
        raise ValueError(f"Expected a list, got {value!r}")
    return {entry["id"]: {key: v for key, v in entry.items() if key != "id"} for entry in value}


ConfigVariableUserIconsAndActions = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="user_icons_and_actions",
    form_spec=lambda context: TransformDataForLegacyFormatOrRecomposeFunction(  # noqa: ARG005
        from_disk=_user_icons_and_actions_from_disk,
        to_disk=_user_icons_and_actions_to_disk,
        wrapped_form_spec=fs.List[Mapping[str, object]](
            element_template=fs.Dictionary(
                elements={
                    "id": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(
                            title=Title("ID"), custom_validate=id_validators()
                        ),
                    ),
                    "icon": fs.DictElement(
                        required=True,
                        parameter_form=LegacyValueSpec.wrap(
                            IconSelector(
                                title=_("Icon"),
                                allow_empty=False,
                                with_emblem=False,
                            )
                        ),
                    ),
                    "title": fs.DictElement(
                        parameter_form=fs.String(title=Title("Title")),
                    ),
                    "url": fs.DictElement(
                        parameter_form=FSTuple(
                            title=Title("Action"),
                            elements=[
                                fs.String(
                                    title=Title("URL"),
                                    help_text=Help(
                                        "This URL is opened when clicking on the action / icon. You "
                                        "can use some macros within the URL which are dynamically "
                                        "replaced for each object. These are:<br>"
                                        "<ul>"
                                        "<li>$HOSTNAME$: Contains the name of the host</li>"
                                        "<li>$HOSTNAME_URL_ENCODED$: Same as above but URL encoded</li>"
                                        "<li>$SERVICEDESC$: Contains the service name "
                                        "(in case this is a service)</li>"
                                        "<li>$SERVICEDESC_URL_ENCODED$: Same as above but URL encoded</li>"
                                        "<li>$HOSTADDRESS$: Contains the network address of the host</li>"
                                        "<li>$HOSTADDRESS_URL_ENCODED$: Same as above but URL encoded</li>"
                                        "<li>$USER_ID$: The user ID of the currently active user</li>"
                                        "</ul>"
                                    ),
                                    field_size=fs.FieldSize.LARGE,
                                ),
                                SingleChoiceExtended(
                                    title=Title("Open in"),
                                    elements=[
                                        SingleChoiceElementExtended(
                                            name="_blank",
                                            title=Title("Load in a new window / tab"),
                                        ),
                                        SingleChoiceElementExtended(
                                            name="_self",
                                            title=Title(
                                                "Load in current content area (keep sidebar)"
                                            ),
                                        ),
                                        SingleChoiceElementExtended(
                                            name="_top",
                                            title=Title("Load as new page (hide sidebar)"),
                                        ),
                                    ],
                                    prefill=fs.DefaultValue("_blank"),
                                ),
                            ],
                        ),
                    ),
                    "toplevel": fs.DictElement(
                        parameter_form=_fs_fixed_true(
                            title=Title("Show in column"),
                            label=Label("Directly show the action icon in the column"),
                            help_text=Help(
                                "Makes the icon appear in the column instead of the drop-down menu."
                            ),
                        ),
                    ),
                    "sort_index": fs.DictElement(
                        parameter_form=fs.Integer(
                            title=Title("Sort index"),
                            help_text=Help(
                                "You can use the sort index to control the order of the "
                                "elements in the column and the menu. The elements are sorted "
                                "from smaller to higher numbers. The action menu icon "
                                "has a sort index of <tt>10</tt>, the graph icon a sort index "
                                "of <tt>20</tt>. All other default icons have a sort index of "
                                "<tt>30</tt> configured."
                            ),
                            custom_validate=[fs.validators.NumberInRange(min_value=0)],
                            prefill=fs.DefaultValue(15),
                        ),
                    ),
                },
            ),
            title=Title("Custom icons and actions"),
            editable_order=False,
        ),
    ),
)


def _custom_service_attributes_from_disk(value: object) -> list[object]:
    """The attributes are stored as a mapping keyed by the ID, the form works on a list."""
    if not isinstance(value, dict):
        raise ValueError(f"Expected a mapping, got {value!r}")
    return list(value.values())


def _custom_service_attributes_to_disk(value: object) -> dict[object, object]:
    if not isinstance(value, list):
        raise ValueError(f"Expected a list, got {value!r}")
    return {entry["ident"]: entry for entry in value}


ConfigVariableCustomServiceAttributes = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="custom_service_attributes",
    form_spec=lambda context: TransformDataForLegacyFormatOrRecomposeFunction(  # noqa: ARG005
        wrapped_form_spec=fs.List(
            element_template=fs.Dictionary(
                elements={
                    "ident": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(
                            title=Title("ID"),
                            help_text=Help(
                                "The ID will be used as internal identifier and the custom "
                                "service attribute will be computed based on the ID. The "
                                "custom service attribute will be named <tt>_[ID]</tt> in "
                                "the core configuration and can be gathered using the "
                                "Livestatus column <tt>custom_variables</tt> using the "
                                "<tt>[ID]</tt>. The custom service attributes are available "
                                "to notification scripts as environment variable named "
                                "<tt>SERVICE_[ID]</tt>."
                            ),
                            custom_validate=[
                                fs.validators.MatchRegex(
                                    regex="^[A-Z_][-A-Z0-9_]*$",
                                    error_msg=Message(
                                        "An identifier must only consist of letters, digits, dash and "
                                        "underscore and it must start with a letter or underscore."
                                    )
                                    + Message(" ")
                                    + Message("Only upper case letters are allowed"),
                                ),
                                create_validation_error_for_mk_user_error(
                                    lambda value: _validate_id(value, "")
                                ),
                            ],
                        ),
                    ),
                    "title": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(title=Title("Title")),
                    ),
                    "type": fs.DictElement(
                        required=True,
                        parameter_form=SingleChoiceExtended(
                            title=Title("Data type"),
                            elements=[
                                SingleChoiceElementExtended(
                                    name="TextAscii", title=Title("Simple Text")
                                )
                            ],
                            prefill=fs.DefaultValue("TextAscii"),
                        ),
                    ),
                },
            ),
            title=Title("Custom service attributes"),
            help_text=Help(
                'These custom service attributes can be assigned to services using the rule set <a href="%(url)s">%(label)s</a>.'
            )
            % {
                "url": "wato.py?mode=edit_ruleset&varname=custom_service_attributes",
                "label": _("Custom service attributes"),
            },
            editable_order=False,
            # Unique IDs are ensured by the transform below, which is executed
            # before the validation function has the chance to validate it and
            # print a custom error message.
            custom_validate=[
                create_validation_error_for_mk_user_error(
                    lambda value: _validate_unique_entries(value, "")
                ),
            ],
        ),
        from_disk=_custom_service_attributes_from_disk,
        to_disk=_custom_service_attributes_to_disk,
    ),
)


def _validate_id(value: str, varprefix: str) -> None:
    internal_ids = [
        "ESCAPE_PLUGIN_OUTPUT",
        "EC_SL",
        "EC_CONTACT",
        "SERVICE_PERIOD",
        "ACTIONS",
    ]
    if value.upper() in internal_ids:
        raise MKUserError(varprefix, _("This ID cannot be used as custom attribute"))


def _validate_unique_entries(value: Sequence[Mapping[str, object]], varprefix: str) -> None:
    seen_titles = []
    for entry in value:
        if entry["title"] in seen_titles:
            raise MKUserError(
                varprefix,
                _("Found multiple entries using the title '%(title)s'") % {"title": entry["title"]},
            )
        seen_titles.append(entry["title"])


def _custom_service_attributes_validate_unique_entries(
    value: Sequence[tuple[str, Mapping[str, Any]]], varprefix: str
) -> None:
    seen_ids = []
    for entry in value:
        if entry[0] in seen_ids:
            raise MKUserError(
                varprefix, _("Found multiple entries using for '%(ident)s'") % {"ident": entry[0]}
            )
        seen_ids.append(entry[0])


def _custom_service_attributes_custom_service_attribute_choices() -> list[
    tuple[str, str, TextInput]
]:
    choices = []
    for ident, attr_spec in active_config.custom_service_attributes.items():
        if attr_spec["type"] == "TextAscii":
            vs = TextInput()
        else:
            raise NotImplementedError
        choices.append((ident, attr_spec["title"], vs))
    return sorted(choices, key=lambda x: x[1])


def _service_tag_rules_validate_unique_entries(
    value: Sequence[tuple[TagGroupID, str, DropdownChoice[TagID]]], varprefix: str
) -> None:
    seen_ids = []
    for entry in value:
        if entry[0] in seen_ids:
            raise MKUserError(
                varprefix, _("Found multiple entries using for '%(ident)s'") % {"ident": entry[0]}
            )
        seen_ids.append(entry[0])


def _service_tag_rules_tag_group_choices() -> list[tuple[TagGroupID, str, DropdownChoice[TagID]]]:
    choices = []
    for tag_group in active_config.tags.tag_groups:
        choices.append(
            (
                tag_group.id,
                tag_group.title,
                DropdownChoice[TagID](
                    choices=list(tag_group.get_tag_choices()),
                ),
            )
        )
    return sorted(choices, key=lambda x: x[1])


ConfigVariableUserDowntimeTimeranges = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="user_downtime_timeranges",
    form_spec=lambda context: ListExtended(  # noqa: ARG005
        element_template=fs.Dictionary(
            elements={
                "title": fs.DictElement(
                    required=True,
                    parameter_form=fs.String(title=Title("Title")),
                ),
                "end": fs.DictElement(
                    required=True,
                    parameter_form=enable_deprecated_alternative(
                        fs.CascadingSingleChoice(
                            title=Title("To"),
                            prefill=fs.DefaultValue("duration"),
                            elements=[
                                fs.CascadingSingleChoiceElement(
                                    name="duration",
                                    title=Title("Duration"),
                                    parameter_form=FSAge(
                                        title=Title("Duration"),
                                        displayed_magnitudes=[
                                            fs.TimeMagnitude.DAY,
                                            fs.TimeMagnitude.HOUR,
                                            fs.TimeMagnitude.MINUTE,
                                        ],
                                        prefill=fs.DefaultValue(24.0 * 60 * 60),
                                    ),
                                ),
                                fs.CascadingSingleChoiceElement(
                                    name="until",
                                    title=Title("Until"),
                                    parameter_form=SingleChoiceExtended(
                                        title=Title("Until"),
                                        elements=[
                                            SingleChoiceElementExtended(
                                                name="next_day",
                                                title=Title("Start of next day"),
                                            ),
                                            SingleChoiceElementExtended(
                                                name="next_week",
                                                title=Title("Start of next week"),
                                            ),
                                            SingleChoiceElementExtended(
                                                name="next_month",
                                                title=Title("Start of next month"),
                                            ),
                                            SingleChoiceElementExtended(
                                                name="next_year",
                                                title=Title("Start of next year"),
                                            ),
                                        ],
                                        prefill=fs.DefaultValue("next_day"),
                                    ),
                                ),
                            ],
                        ),
                    ),
                ),
            },
        ),
        title=Title("Downtime duration presets"),
        prefill=fs.DefaultValue([]),
    ),
)

ConfigVariableBuiltinIconVisibility = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="builtin_icon_visibility",
    form_spec=lambda context: _fs_keyed_by_first_tuple_element(  # noqa: ARG005
        fs.List[tuple[object, ...]](
            element_template=FSTuple(
                elements=[
                    SingleChoiceExtended[str](
                        title=Title("Icon"),
                        elements=lambda: sorted(
                            (
                                SingleChoiceElementExtended(
                                    name=id_,
                                    # astrein: disable=localization
                                    title=Title(class_.title),
                                )
                                for id_, class_ in icon_and_action_registry.items()
                            ),
                            key=lambda element: element.title.localize(
                                translate_to_current_language
                            ),
                        ),
                    ),
                    fs.Dictionary(
                        elements={
                            "toplevel": fs.DictElement(
                                parameter_form=fs.BooleanChoice(
                                    title=Title("Show in column"),
                                    label=Label("Directly show the action icon in the column"),
                                    help_text=Help(
                                        "Makes the icon appear in the column instead "
                                        "of the drop-down menu."
                                    ),
                                    prefill=fs.DefaultValue(True),
                                ),
                            ),
                            "sort_index": fs.DictElement(
                                parameter_form=fs.Integer(
                                    title=Title("Sort index"),
                                    help_text=Help(
                                        "You can use the sort index to control the order of the "
                                        "elements in the column and the menu. The elements are sorted "
                                        "from smaller to higher numbers. The action menu icon "
                                        "has a sort index of <tt>10</tt>, the graph icon a sort index "
                                        "of <tt>20</tt>. All other default icons have a sort index of "
                                        "<tt>30</tt> configured."
                                    ),
                                    custom_validate=[fs.validators.NumberInRange(min_value=0)],
                                    prefill=fs.DefaultValue(0),
                                ),
                            ),
                        },
                    ),
                ],
            ),
            title=Title("Built-in icon visibility"),
            editable_order=False,
            help_text=Help(
                "You can use this option to change the default visibility "
                "options of the built-in icons. You can change whether or not "
                "the icons are shown in the pop-up menu or on top level and "
                "change the sorting of the icons."
            ),
        ),
    ),
)

ConfigVariableServiceViewGrouping = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="service_view_grouping",
    form_spec=lambda context: fs.List(  # noqa: ARG005
        element_template=fs.Dictionary(
            elements={
                "title": fs.DictElement(
                    required=True,
                    parameter_form=fs.String(title=Title("Title to show for the group")),
                ),
                "pattern": fs.DictElement(
                    required=True,
                    parameter_form=fs.RegularExpression(
                        title=Title("Grouping expression"),
                        help_text=Help(
                            "This regular expression is used to match the services to be put "
                            "into this group. You can use prefix match "
                            "regular expressions here. In the regular "
                            "expressions, you can use match groups. Matched "
                            "services with the same match groups will be put "
                            "in the same group."
                        ),
                        predefined_help_text=fs.MatchingScope.PREFIX,
                    ),
                ),
                "min_items": fs.DictElement(
                    required=True,
                    parameter_form=fs.Integer(
                        title=Title("Minimum number of items to create a group"),
                        help_text=Help(
                            "When less than these items are found for a group, the services "
                            "are not shown grouped together."
                        ),
                        custom_validate=[fs.validators.NumberInRange(min_value=2)],
                        prefill=fs.DefaultValue(2),
                    ),
                ),
            },
        ),
        title=Title("Grouping of services in table views"),
        help_text=Help(
            "You can use this option to make the service table views fold services matching "
            "the given patterns into groups. Only services in state <i>OK</i> will be folded "
            "together. Groups of only one service will not be rendered. If multiple patterns "
            "match a service, the service will be added to the first matching group."
        ),
        add_element_label=Label("Add new grouping definition"),
    ),
)

ConfigVariableAcknowledgeProblems = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="acknowledge_problems",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Acknowledge problems"),
        elements={
            "ack_sticky": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title(
                        "Ignore status changes until services/hosts are OK/UP again (sticky)"
                    ),
                    label=Label("Enable"),
                    prefill=fs.DefaultValue(False),
                ),
            ),
            "ack_persistent": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title("Keep comment after acknowledgment expires (persistent comment)"),
                    label=Label("Enable"),
                    prefill=fs.DefaultValue(False),
                ),
            ),
            "ack_notify": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title(
                        "Notify affected users if notification rules are in place (send notifications)"
                    ),
                    label=Label("Enable"),
                    prefill=fs.DefaultValue(True),
                ),
            ),
            "ack_expire": fs.DictElement(
                required=True,
                parameter_form=FSAge(
                    title=Title("Default expiration time (relative)"),
                    displayed_magnitudes=[
                        fs.TimeMagnitude.DAY,
                        fs.TimeMagnitude.HOUR,
                        fs.TimeMagnitude.MINUTE,
                    ],
                    custom_validate=[fs.validators.NumberInRange(min_value=60)],
                    prefill=fs.DefaultValue(3600.0),
                ),
            ),
        },
    ),
)

ConfigVariableDefaultTemperatureUnit = ConfigVariable(
    group=ConfigVariableGroupUserInterface,
    primary_domain=ConfigDomainGUI,
    ident="default_temperature_unit",
    form_spec=lambda context: SingleChoiceExtended(  # noqa: ARG005
        title=Title("Default temperature unit"),
        help_text=Help(
            "Set the default temperature unit used for graphs and Perf-O-Meters. The option can "
            "be configured individually for each user in the user settings."
        ),
        elements=_fs_single_choice_elements(temperature_unit_choices()),
        prefill=fs.DefaultValue(TemperatureUnit.CELSIUS.value),
    ),
)


def _trusted_cas_help() -> Help:
    return Help(
        "Whenever a server component of Checkmk opens an SSL connection, it uses the "
        "certificate authorities configured here for verifying the SSL certificate of "
        "the destination server. This is used for example when performing Setup "
        "replication to remote sites or when special agents are communicating via HTTPS. "
        "The CA certificates configured here will be written to the CA bundle %(ca_bundle)s."
    ) % {"ca_bundle": str(site_neutral_path(ConfigDomainCACertificates.trusted_cas_file))}


def _use_system_wide_cas_element() -> fs.DictElement[bool]:
    return fs.DictElement(
        required=True,
        parameter_form=fs.BooleanChoice(
            title=Title("Use system wide CAs"),
            help_text=Help(
                "All supported Linux distributions provide a mechanism of managing "
                "trusted CAs. Depending on your Linux distributions the paths where "
                "these CAs are stored and the commands to manage the CAs differ. "
                "Please check out the documentation of your Linux distribution "
                "in case you want to customize trusted CAs system wide. You can "
                "choose here to trust the system wide CAs here. Checkmk will search "
                "these directories for system wide CAs: %(search_paths)s"
            )
            % {
                "search_paths": ", ".join(
                    ConfigDomainCACertificates.system_wide_trusted_ca_search_paths
                )
            },
            label=Label("Trust system wide configured CAs"),
        ),
    )


def _trusted_cas_list_element(title: Title) -> fs.DictElement[Sequence[str]]:
    return fs.DictElement(
        required=True,
        parameter_form=CACertificates(
            title=title,
            help_text=Help(
                "Only accepting HTTPS connections with a server which certificate "
                "is signed with one of the CAs that are listed here. That way it is "
                "guaranteed that it is communicating only with the authentic server. "
                "If you use self signed certificates for you server then enter that "
                "certificate here."
            ),
            element_template=CACertificate(
                title=Title("Certificate chain (root / intermediate certificate)")
            ),
            prefill=fs.DefaultValue([]),
            add_element_label=Label("Add new CA certificate or chain"),
            editable_order=False,
        ),
    )


def _central_trusted_cas() -> Sequence[str]:
    value, _origin = effective_value(
        load_configuration_settings(), "trusted_certificate_authorities"
    )
    match value:
        case {"trusted_cas": list() as cas} if all(isinstance(ca, str) for ca in cas):
            return cas
    raise TypeError(f"Invalid global trusted CAs: {value!r}")


def _trusted_cas_dictionary(
    inherited: Mapping[str, fs.DictElement[Any]],
) -> fs.Dictionary:
    return fs.Dictionary(
        title=Title("Trusted certificate authorities for SSL"),
        help_text=_trusted_cas_help(),
        elements={
            "use_system_wide_cas": _use_system_wide_cas_element(),
            **inherited,
            "trusted_cas": _trusted_cas_list_element(Title("Manually added")),
        },
    )


def _split_trusted_cas(value: object, central_cas: Sequence[str]) -> Mapping[str, object]:
    match value:
        case {"use_system_wide_cas": bool() as use_system_wide_cas, "trusted_cas": list() as cas}:
            return {
                "use_system_wide_cas": use_system_wide_cas,
                "inherited": [pem for pem in central_cas if pem in cas],
                "trusted_cas": [pem for pem in cas if pem not in central_cas],
            }
        case _:
            raise ValueError(f"Invalid trusted CAs: {value!r}")


def _merge_trusted_cas(value: object) -> Mapping[str, object]:
    match value:
        case {
            "use_system_wide_cas": bool() as use_system_wide_cas,
            "inherited": list() as chosen,
            "trusted_cas": list() as own,
        }:
            return {
                "use_system_wide_cas": use_system_wide_cas,
                "trusted_cas": [*chosen, *(pem for pem in own if pem not in chosen)],
            }
        case _:
            raise ValueError(f"Invalid trusted CAs: {value!r}")


def _trusted_cas_form(
    context: GlobalSettingsContext, central_trusted_cas: Callable[[], Sequence[str]]
) -> fs.FormSpec[Any]:
    central_cas = central_trusted_cas() if context.edits_site_specific_value else ()
    if not central_cas:
        return _trusted_cas_dictionary({})
    return TransformDataForLegacyFormatOrRecomposeFunction(
        wrapped_form_spec=_trusted_cas_dictionary(
            {
                "inherited": fs.DictElement(
                    required=True,
                    parameter_form=CACertificateChoice(
                        title=Title("Inherited from global settings"),
                        certificates=central_cas,
                    ),
                )
            }
        ),
        from_disk=lambda value: _split_trusted_cas(value, central_cas),
        to_disk=_merge_trusted_cas,
    )


ConfigVariableTrustedCertificateAuthorities = ConfigVariable(
    group=ConfigVariableGroupSiteManagement,
    primary_domain=ConfigDomainCACertificates,
    hints=lambda _context: [
        ConfigVariableHint(
            html.HTML.without_escaping(
                _(
                    "Warning: changing these settings will affect all outgoing HTTPS requests, "
                    "including online license verification."
                )
            )
        )
    ],
    ident="trusted_certificate_authorities",
    form_spec=lambda context: _trusted_cas_form(context, _central_trusted_cas),
)

ConfigVariableTrustedCertificateAuthorities.add_config_domain_affected_by_change(ConfigDomainCore)

ConfigVariableSiteSubjectAlternativeNames = ConfigVariable(
    group=ConfigVariableGroupSiteManagement,
    primary_domain=ConfigDomainSiteCertificate,
    ident="site_subject_alternative_names",
    need_restart=True,
    form_spec=lambda context: ListExtended(  # noqa: ARG005
        element_template=fs.String(
            custom_validate=[HostAddressValidator()],
        ),
        title=Title("Site certificate subject alternative names"),
        help_text=Help(
            "Set the host names or IP addresses of the site. "
            "The entries will be added as additional subject alternative names (SANs) to the site "
            "certificate, alongside the default SANs. "
            "Configuring this allows proper server name identification when connecting to the site "
            "via TLS, for example for instrumented applications connecting to the OpenTelemetry "
            "collector.\\n"
            "Note: Changing this setting will trigger re-issuance of the site certificate by the "
            "site CA. "
            "In distributed setups, configure SANs separately for each site in the distributed "
            "monitoring configuration."
        ),
        prefill=fs.DefaultValue([]),
    ),
)


ConfigVariableAgentControllerCertificates = ConfigVariable(
    group=ConfigVariableGroupSiteManagement,
    primary_domain=ConfigDomainGUI,
    ident="agent_controller_certificates",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Agent certificates"),
        help_text=Help("Settings for certificates issued to registered agents."),
        elements={
            "lifetime_in_months": fs.DictElement(
                required=True,
                parameter_form=SingleChoiceExtended[int](
                    title=Title("Lifetime of certificates"),
                    help_text=Help(
                        "This setting limits the validity of agent certificates."
                        " Active agents (i.e., the Agent Controller is running as a daemon)"
                        " will automatically call the Checkmk site for renewal when"
                        " certificates are about to expire. Hence, with this"
                        " setting, you can assure that registrations of inactive agents"
                        " expire after a given time."
                    ),
                    elements=[
                        SingleChoiceElementExtended(name=3, title=Title("3 months")),
                        SingleChoiceElementExtended(name=6, title=Title("6 months")),
                        SingleChoiceElementExtended(name=12, title=Title("1 year")),
                        SingleChoiceElementExtended(name=24, title=Title("2 years")),
                        SingleChoiceElementExtended(name=60, title=Title("5 years")),
                        SingleChoiceElementExtended(name=120, title=Title("10 years")),
                        SingleChoiceElementExtended(name=600, title=Title("50 years")),
                    ],
                    prefill=fs.DefaultValue(3),
                ),
            ),
        },
    ),
)

RestAPIETagLocking = ConfigVariable(
    group=ConfigVariableGroupSiteManagement,
    primary_domain=ConfigDomainGUI,
    ident="rest_api_etag_locking",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("REST API: Use HTTP ETags for optimistic locking"),
        help_text=Help(
            "When multiple HTTP clients want to update an object at the same time, "
            "it can happen that the slower client will overwrite changes by the faster one. "
            "This is commonly referred to as the 'lost update problem'. To prevent this "
            "situation from happening, the REST API of Checkmk does 'optimistic locking' using "
            "HTTP ETag headers. In this case the Object's ETag has to be sent to the server "
            "with a HTTP If-Match header. This behavior can be deactivated, but this will "
            "allow the 'lost update problem' to occur."
        ),
    ),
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
#   | Global Configuration for Setup                                       |
#   '----------------------------------------------------------------------'


ConfigVariableWATOMaxSnapshots = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_max_snapshots",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Number of configuration snapshots to keep"),
        help_text=Help(
            "Whenever you successfully activate changes a snapshot of the configuration "
            "will be created. You can also create snapshots manually. Setup will delete old "
            "snapshots when the maximum number of snapshots is reached."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)

ConfigVariableWATOActivateChangesCommentMode = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_activate_changes_comment_mode",
    form_spec=lambda context: SingleChoiceExtended[str](  # noqa: ARG005
        title=Title("Comment for activation of changes"),
        help_text=Help(
            "Whether or not Checkmk should ask the user for a comment before activating a "
            "configuration change."
        ),
        elements=[
            SingleChoiceElementExtended(name="enforce", title=Title("Require a comment")),
            SingleChoiceElementExtended(
                name="optional", title=Title("Ask for an optional comment")
            ),
            SingleChoiceElementExtended(name="disabled", title=Title("Do not ask for a comment")),
        ],
        prefill=fs.DefaultValue("enforce"),
    ),
)

ConfigVariableWATOActivationMethod = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_activation_method",
    form_spec=lambda context: SingleChoiceExtended[str](  # noqa: ARG005
        title=Title("Restart mode for Nagios"),
        help_text=Help("Restart or reload Nagios when changes are activated"),
        elements=[
            SingleChoiceElementExtended(name="restart", title=Title("Restart")),
            SingleChoiceElementExtended(name="reload", title=Title("Reload")),
        ],
        prefill=fs.DefaultValue("restart"),
    ),
)

ConfigVariableWATOHideFilenames = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_hide_filenames",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Hide internal folder names in Setup"),
        label=Label("hide folder names"),
        help_text=Help(
            "When enabled, then the internal names of Setup folders in the file system "
            "are not shown. They will automatically be derived from the names of the folders "
            "when a new folder is being created. Disable this option if you want to see and "
            "set the file names manually."
        ),
    ),
)

ConfigVariableWATOHideHosttags = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_hide_hosttags",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Hide host tags in Setup folder view"),
        label=Label("hide host tags"),
        help_text=Help("When enabled, host tags are no longer shown within the Setup folder view"),
    ),
)

ConfigVariableWATOHideVarnames = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_hide_varnames",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Hide names of configuration variables"),
        label=Label("hide variable names"),
        help_text=Help(
            "When enabled, internal configuration variable names of Checkmk are hidden "
            "from the user (for example in the rule editor)"
        ),
    ),
)

ConfigVariableWATOUseGit = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_use_git",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Use GIT version control for Setup"),
        label=Label("enable GIT version control"),
        help_text=Help(
            "When enabled, all changes of configuration files are tracked with the "
            "version control system GIT. You need to make sure that git is installed "
            "on your monitoring server. The version history currently cannot be viewed "
            "via the web GUI. Please use git command line tools within your Checkmk "
            "configuration directory. If you want easier tracking of configuration file changes "
            "simply enable the global settings option <tt>Pretty print configuration files</tt>"
        ),
    ),
)

ConfigVariableWATOPrettyPrintConfig = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_pprint_config",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Pretty-Print configuration files"),
        label=Label("pretty-print configuration files"),
        help_text=Help(
            "When enabled, most of the configuration files are pretty printed and easier to read. "
            "On the downside, however, pretty printing bigger configurations can be quite slow - "
            "so the overall Setup GUI performance will decrease."
        ),
    ),
)

ConfigVariableWATOHideFoldersWithoutReadPermissions = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_hide_folders_without_read_permissions",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Hide folders without read permissions"),
        label=Label("hide folders without read permissions"),
        help_text=Help(
            "When enabled, a subfolder is not shown, when the user does not have sufficient "
            "permissions to this folder and all of its subfolders. However, the subfolder is "
            "shown if the user has permissions to any of its subfolder."
        ),
    ),
)

ConfigVariableWATOIconCategories = ConfigVariable(
    group=ConfigVariableGroupWATO,
    primary_domain=ConfigDomainGUI,
    ident="wato_icon_categories",
    form_spec=lambda context: ListExtended(  # noqa: ARG005
        element_template=FSTuple(
            elements=[
                fs.String(
                    title=Title("ID"),
                    custom_validate=id_validators(),
                ),
                fs.String(
                    title=Title("Title"),
                    custom_validate=[not_empty()],
                ),
            ],
            layout="horizontal",
        ),
        title=Title("Icon categories"),
        help_text=Help(
            "You can customize the list of icon categories to be able to assign "
            'your <a href="wato.py?mode=icons">custom icons</a> to these categories. '
            "They will then be shown under this category in the icon selector."
        ),
        prefill=fs.DefaultValue([]),
    ),
)

# .
#   .--User management-----------------------------------------------------.
#   |          _   _                 __  __                 _              |
#   |         | | | |___  ___ _ __  |  \/  | __ _ _ __ ___ | |_            |
#   |         | | | / __|/ _ \ '__| | |\/| |/ _` | '_ ` _ \| __|           |
#   |         | |_| \__ \  __/ |    | |  | | (_| | | | | | | |_            |
#   |          \___/|___/\___|_|    |_|  |_|\__, |_| |_| |_|\__|           |
#   |                                       |___/                          |
#   +----------------------------------------------------------------------+
#   | Global settings for users and LDAP connector.                        |
#   '----------------------------------------------------------------------'


ConfigVariableDefaultDynamicVisualsPermission = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="default_dynamic_visual_permission",
    form_spec=lambda context: fs.SingleChoice(  # noqa: ARG005
        title=Title("Default dynamic visuals permission"),
        help_text=Help(
            "Default permission for dynamic visuals (dashboards, views, etc.). If set to 'yes' "
            "all roles (including built-in roles) will have the permission to view dynamic "
            "visuals by default. If set to 'no' only the admin role can view dynamic visuals "
            "by default. "
            "Note: Applying this setting will cause a reload of apache."
        ),
        elements=[
            fs.SingleChoiceElement(name="yes", title=Title("yes")),
            fs.SingleChoiceElement(name="no", title=Title("no")),
        ],
        prefill=fs.DefaultValue("yes"),
    ),
    # Reload of apache required because dynamic visual permissions are registered during startup
    need_apache_reload=True,
)

ConfigVariableLogLogonFailures = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="log_logon_failures",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Logging of logon failures"),
        label=Label("Enable logging of logon failures"),
        help_text=Help(
            "This option enables automatic logging of failed logons. "
            "If enabled, the username and client IP, which the request "
            "is coming from, are logged."
        ),
    ),
)

ConfigVariableRequireTwoFactorAllUsers = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="require_two_factor_all_users",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Enforce two-factor authentication"),
        help_text=Help(
            "Enabling this option will enforce two-factor authentication for all users. "
            "Enabling this setting will override role based two-factor enforcement. "
            "Automation users are exempt, as they cannot use two-factor authentication."
        ),
        label=Label("Enforce for all users"),
    ),
)

ConfigVariableLockOnLogonFailures = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="lock_on_logon_failures",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=fs.Integer(
            label=Label("Number of logon failures to lock the account"),
            prefill=fs.DefaultValue(1),
            custom_validate=[fs.validators.NumberInRange(min_value=1)],
        ),
        title=Title("Lock user accounts after N logon failures"),
        label=Label("Activate automatic locking of user accounts"),
        help_text=Help(
            "This options enables automatic locking of user accounts "
            "after the configured number of consecutive invalid login "
            "attempts."
            "<ul>"
            "<li>Admin users can unlock accounts.</li>"
            "<li>Timeouts will always take priority but "
            "all attempts will still be tracked.</li>"
            "<li>These attempts include failed two factor "
            "authentication events.</li>"
            "</ul>"
            "Beware: Also the admin users will "
            "be locked that way. You need to manually edit "
            "<tt>etc/htpasswd</tt> and remove the <tt>!</tt> in case "
            "you are locked out completely."
        ),
    ),
)

ConfigVariableTimeoutOnLogonFailures = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="time_based_lock_out_enabled",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Timeout user accounts and IP addresses after multiple failed logon attempts"),
        label=Label("Enable login timeout"),
        help_text=Help(
            "This options enables automatic timing out of user accounts "
            "after a number of consecutive invalid login attempts."
            "<ul>"
            "<li>These attempts include failed two factor "
            "authentication events.</li>"
            "<li> Users have 5 attempts before timeout.</li>"
            "<li> If 2 unique users from the same IP are timed out, a 15 minute IP timeout is applied.</li>"
            "<li> Failed attempts are tracked in 3 minute intervals</li>"
            "</ul>"
        ),
    ),
)

ConfigVariablePasswordPolicy = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="password_policy",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Password policy for local accounts"),
        help_text=Help(
            "You can define some rules that every user password must meet. By default, "
            "all passwords are accepted, even ones which are made of only a single character, "
            "which is obviously a bad idea. Using this option, you can enforce your users "
            "to choose more secure passwords."
        ),
        elements={
            "min_length": fs.DictElement(
                required=False,
                parameter_form=fs.Integer(
                    title=Title("Minimum password length"),
                    prefill=fs.DefaultValue(12),
                    custom_validate=[fs.validators.NumberInRange(min_value=1)],
                ),
            ),
            "num_groups": fs.DictElement(
                required=False,
                parameter_form=fs.Integer(
                    title=Title("Number of character groups to use"),
                    help_text=Help(
                        "Force the user to choose a password that contains characters from at least "
                        "this number of different character groups. "
                        "Character groups are: <ul>"
                        "<li>lowercase letters</li>"
                        "<li>uppercase letters</li>"
                        "<li>digits</li>"
                        "<li>special characters such as an underscore or dash</li>"
                        "</ul>"
                    ),
                    prefill=fs.DefaultValue(1),
                    custom_validate=[fs.validators.NumberInRange(min_value=1, max_value=4)],
                ),
            ),
            "max_age": fs.DictElement(
                required=False,
                parameter_form=FSAge(
                    title=Title("Maximum age of passwords"),
                    displayed_magnitudes=[fs.TimeMagnitude.DAY],
                    prefill=fs.DefaultValue(float(365 * 86400)),
                    custom_validate=[fs.validators.NumberInRange(min_value=1)],
                ),
            ),
            "wordlist_check": fs.DictElement(
                required=False,
                parameter_form=fs.BooleanChoice(
                    title=Title("Common password wordlist"),
                    help_text=Help(
                        "Prevent users from setting new passwords which are within the Checkmk common password list or include their username."
                    ),
                    prefill=fs.DefaultValue(True),
                    label=Label("Prevent passwords within wordlist"),
                ),
            ),
        },
    ),
)

ConfigVariableSessionManagement = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="session_mgmt",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Session management"),
        elements={
            "max_duration": fs.DictElement(
                required=False,
                parameter_form=fs.Dictionary(
                    title=Title("Maximum session duration"),
                    elements={
                        "enforce_reauth": fs.DictElement(
                            required=True,
                            parameter_form=FSAge(
                                title=Title("Enforce re-authentication after"),
                                displayed_magnitudes=[
                                    fs.TimeMagnitude.MINUTE,
                                    fs.TimeMagnitude.HOUR,
                                    fs.TimeMagnitude.DAY,
                                ],
                                help_text=Help(
                                    "Define the maximum allowed session "
                                    "duration. If reached, the user has to "
                                    "re-authenticate. Sessions are not set "
                                    "to persist on browser termination.",
                                ),
                                prefill=fs.DefaultValue(86400.0),
                                custom_validate=[fs.validators.NumberInRange(min_value=60)],
                            ),
                        ),
                        "enforce_reauth_warning_threshold": fs.DictElement(
                            required=False,
                            parameter_form=FSAge(
                                title=Title("Advise re-authentication before termination"),
                                displayed_magnitudes=[
                                    fs.TimeMagnitude.MINUTE,
                                    fs.TimeMagnitude.HOUR,
                                    fs.TimeMagnitude.DAY,
                                ],
                                help_text=Help(
                                    "Warn users at a specified time before "
                                    "the maximum session duration is reached "
                                    "to aid users in preserving data.",
                                ),
                                prefill=fs.DefaultValue(900.0),
                                custom_validate=[fs.validators.NumberInRange(min_value=60)],
                            ),
                        ),
                    },
                    custom_validate=[_validate_max_duration],
                ),
            ),
            "user_idle_timeout": fs.DictElement(
                required=False,
                parameter_form=form_spec_idle_timeout_duration(),
            ),
        },
    ),
)


def _validate_max_duration(d: Mapping[str, object]) -> None:
    if "enforce_reauth_warning_threshold" not in d:
        return
    enforce_reauth = d["enforce_reauth"]
    warning_threshold = d["enforce_reauth_warning_threshold"]
    assert isinstance(enforce_reauth, int | float)
    assert isinstance(warning_threshold, int | float)
    if enforce_reauth > warning_threshold:
        return
    raise fs.validators.ValidationError(
        Message("Warning threshold must be smaller than maximum session duration")
    )


ConfigVariableSingleUserSession = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="single_user_session",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=FSAge(
            displayed_magnitudes=[fs.TimeMagnitude.MINUTE, fs.TimeMagnitude.HOUR],
            label=Label("Session timeout:"),
            prefill=fs.DefaultValue(60.0),
            custom_validate=[fs.validators.NumberInRange(min_value=30)],
        ),
        title=Title("Limit login to single session at a time"),
        label=Label("Users can only login from one client at a time"),
        help_text=Help(
            "Normally, a user can log in to the GUI from an unlimited number of clients at "
            "the same time. If you want to enforce your users to be able to log in only once "
            "(from one client, which means device and browser), you can enable this option. "
            "When the user logs out or is inactive for the configured amount of time, the "
            "session is invalidated automatically and the user has to log in again from the "
            "current or another device."
        ),
    ),
)

ConfigVariableLDAPQuarantinePeriod = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="ldap_quarantine_period",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        parameter_form=FSAge(
            displayed_magnitudes=[fs.TimeMagnitude.DAY, fs.TimeMagnitude.HOUR],
            label=Label("Retention period:"),
            prefill=fs.DefaultValue(2592000.0),
            custom_validate=[fs.validators.NumberInRange(min_value=3600)],
        ),
        title=Title("Quarantine LDAP users before deletion"),
        label=Label("Quarantine users that vanished from the directory instead of deleting them"),
        help_text=Help(
            "When a user that was synchronized from an LDAP connection is no longer found "
            "during synchronization, Checkmk normally deletes the account immediately. With "
            "this option enabled, the account is instead locked and placed into quarantine: it "
            "stays visible to administrators but can no longer log in. If the user reappears in "
            "the directory before the retention period elapses, the account is automatically "
            "reactivated. Otherwise it is deleted once the retention period has passed. Disable "
            "this option to restore the immediate-deletion behavior."
        ),
    ),
)

ConfigVariableUserSecurityNotifications = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="user_security_notification_duration",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("User security notification duration"),
        help_text=Help(
            "If a user has an email address associated with their account, "
            "the user will not be shown a security notification in their user "
            "tab."
            "If a user does not have an associated email they will be shown "
            "an undismissable message in their user tab for the duration "
            "defined by this setting."
        ),
        elements={
            "max_duration": fs.DictElement(
                required=True,
                parameter_form=FSAge(
                    displayed_magnitudes=[
                        fs.TimeMagnitude.DAY,
                        fs.TimeMagnitude.HOUR,
                        fs.TimeMagnitude.MINUTE,
                    ],
                    label=Label("Session timeout:"),
                    prefill=fs.DefaultValue(604800.0),
                    title=Title("Display time for user security messages"),
                    custom_validate=[_validate_min],
                ),
            ),
            "update_existing_duration": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title("Update existing security notifications"),
                    label=Label("Retroactively apply max duration to existing notifications"),
                    help_text=Help(
                        "Update existing security notifications to use the new max duration."
                    ),
                ),
            ),
        },
    ),
)


def _validate_min(value: float) -> None:
    if value < 900:
        raise fs.validators.ValidationError(
            Message("The minimum duration may not be less than 15 minutes")
        )


def _role_selection() -> MultipleChoiceExtended:
    return MultipleChoiceExtended(
        title=Title("User roles"),
        help_text=Help("Specify the initial roles of an automatically created user."),
        prefill=fs.DefaultValue(["user"]),
        layout=MultipleChoiceExtendedLayout.checkbox_list,
        elements=[
            MultipleChoiceElementExtended(
                name=ident,
                title=Title(alias),  # astrein: disable=localization
            )
            for ident, alias in _list_roles()
        ],
    )


def _contactgroup_selection() -> MultipleChoiceExtended:
    return MultipleChoiceExtended(
        title=Title("Contact groups"),
        help_text=Help("Specify the initial contact groups of an automatically created user."),
        layout=MultipleChoiceExtendedLayout.checkbox_list,
        elements=[
            MultipleChoiceElementExtended(
                name=ident,
                title=Title(alias),  # astrein: disable=localization
            )
            for ident, alias in _list_contactgroups()
        ],
    )


ConfigVariableDefaultUserProfile = ConfigVariable(
    group=ConfigVariableGroupUserManagement,
    primary_domain=ConfigDomainGUI,
    ident="default_user_profile",
    form_spec=lambda context: fs.Dictionary(  # noqa: ARG005
        title=Title("Default user profile"),
        help_text=Help(
            "With this option you can specify the attributes a user which is created during "
            'its initial login gets added. For example, the default is to add the role "user" '
            "to all automatically created users."
        ),
        elements={
            "roles": fs.DictElement(
                required=True,
                parameter_form=_role_selection(),
            ),
            "contactgroups": fs.DictElement(
                required=True,
                parameter_form=_contactgroup_selection(),
            ),
            "force_authuser": fs.DictElement(
                required=True,
                parameter_form=fs.BooleanChoice(
                    title=Title("Visibility of hosts/services"),
                    label=Label("Only show hosts and services the user is a contact for"),
                    help_text=Help(
                        "Specify the initial setting for an automatically created user."
                    ),
                ),
            ),
        },
    ),
)


def _list_roles() -> list[tuple[str, str]]:
    roles = load_roles()
    return [(i, r["alias"]) for i, r in roles.items()]


def _list_contactgroups() -> list[tuple[GroupName, str]]:
    contact_groups = load_contact_group_information()
    entries = [(c, g["alias"]) for c, g in contact_groups.items()]
    return sorted(entries)


def find_usages_of_contact_group_in_default_user_profile(
    name: GroupName, global_config: GlobalSettings
) -> list[tuple[str, str]]:
    """Used in default_user_profile?"""
    used_in = []
    domain = ConfigVariableDefaultUserProfile.primary_domain()
    configured = global_config.get("default_user_profile", {})
    default_value = domain.default_globals()["default_user_profile"]
    if (configured and name in configured["contactgroups"]) or name in default_value[
        "contactgroups"
    ]:
        used_in.append(
            (
                "%s" % (_("Default user profile")),
                makeuri_contextless(
                    request,
                    [("varname", "default_user_profile")],
                    filename="global_settings.py",
                ),
            )
        )
    return used_in


# .
#   .--Check_MK------------------------------------------------------------.
#   |              ____ _               _        __  __ _  __              |
#   |             / ___| |__   ___  ___| | __   |  \/  | |/ /              |
#   |            | |   | '_ \ / _ \/ __| |/ /   | |\/| | ' /               |
#   |            | |___| | | |  __/ (__|   <    | |  | | . \               |
#   |             \____|_| |_|\___|\___|_|\_\___|_|  |_|_|\_\              |
#   |                                      |_____|                         |
#   +----------------------------------------------------------------------+
#   |  Operation mode of Checkmk                                          |
#   '----------------------------------------------------------------------'


ConfigVariableGroupCheckExecution = ConfigVariableGroup(
    title=_l("Execution of checks"),
    sort_index=10,
    icon=IconNames.reminders,
    description=_l("Configures how checks technically run against hosts"),
)


def use_new_descriptions_for_form_spec(context: GlobalSettingsContext) -> fs.Dictionary:  # noqa: ARG001
    def use_new_service_name(title: Title, label: Label | None = None) -> fs.DictElement[bool]:
        return fs.DictElement(
            required=True,
            parameter_form=fs.BooleanChoice(
                title=title,
                label=label or Label("Use the new service name"),
            ),
        )

    return fs.Dictionary(
        title=Title("Use new service names"),
        ignored_elements=("megaraid_vdisks",),
        elements={
            "aix_memory": use_new_service_name(
                Title("Memory usage for %(os)s hosts") % {"os": "AIX"}
            ),
            "barracuda_mailqueues": use_new_service_name(Title("Barracuda: mail queue")),
            "brocade_sys_mem": use_new_service_name(
                Title("Main memory usage for Brocade fibre channel switches")
            ),
            "casa_cpu_temp": use_new_service_name(Title("Casa module: CPU temperature")),
            "cisco_mem": use_new_service_name(
                Title("Cisco memory usage (%(check)s)") % {"check": "cisco_mem"}
            ),
            "cisco_mem_asa": use_new_service_name(
                Title("Cisco memory usage (%(check)s)") % {"check": "cisco_mem_asa"}
            ),
            "cisco_mem_asa64": use_new_service_name(
                Title("Cisco memory usage (%(check)s)") % {"check": "cisco_mem_asa64"}
            ),
            "cmciii_psm_current": use_new_service_name(Title("Rittal CMC-III Units: Current")),
            "cmciii_temp": use_new_service_name(Title("Rittal CMC-III Units: Temperatures")),
            "cmciii_lcp_airin": use_new_service_name(
                Title("Rittal CMC-III LCP: Air In and Temperature")
            ),
            "cmciii_lcp_airout": use_new_service_name(
                Title("Rittal CMC-III LCP: Air Out Temperature")
            ),
            "cmciii_lcp_water": use_new_service_name(
                Title("Rittal CMC-III LCP: Water In/Out Temperature")
            ),
            "cmk_inventory": use_new_service_name(
                Title("Monitor hosts for unchecked services (Checkmk Discovery)")
            ),
            "db2_mem": use_new_service_name(Title("DB2 memory usage")),
            "df": use_new_service_name(Title("Used space in file systems")),
            "df_netapp": use_new_service_name(Title("NetApp filers: used space in file systems")),
            "df_netapp32": use_new_service_name(
                Title("NetApp filers: used space in file system using 32-bit counters")
            ),
            "docker_container_mem": use_new_service_name(
                Title("Memory usage of Docker containers")
            ),
            "enterasys_temp": use_new_service_name(Title("Enterasys switch: temperature")),
            "esx_vsphere_datastores": use_new_service_name(
                Title("VMware ESX host systems: Used space")
            ),
            "esx_vsphere_hostsystem_mem_usage": use_new_service_name(
                Title("Main memory usage of ESX host system")
            ),
            "esx_vsphere_hostsystem_mem_usage_cluster": use_new_service_name(
                Title("Memory usage of ESX Clusters")
            ),
            "etherbox_temp": use_new_service_name(Title("Etherbox / MessPC: sensor temperature")),
            "fortigate_memory": use_new_service_name(
                Title("Memory usage of Fortigate devices (fortigate_memory)")
            ),
            "fortigate_memory_base": use_new_service_name(
                Title("Memory usage of Fortigate devices (fortigate_memory_base)")
            ),
            "fortigate_node_memory": use_new_service_name(Title("FortiGate node memory")),
            "hr_fs": use_new_service_name(Title("Used space in file systems via SNMP")),
            "hr_mem": use_new_service_name(Title("HR: Used memory via SNMP")),
            # TODO: can be removed when
            #  cmk.update_config.plugins.actions.rulesets._force_old_http_service_description
            #  can be removed
            "http": use_new_service_name(
                Title(
                    "Check HTTP: use HTTPS instead of HTTP for SSL/TLS connections (deprecated/ineffective)"
                )
            ),
            "huawei_switch_mem": use_new_service_name(
                Title("Memory percentage used of devices with modules (Huawei)")
            ),
            "hyperv_vms": use_new_service_name(Title("Hyper-V Server: State of VMs")),
            "ibm_svc_mdiskgrp": use_new_service_name(
                Title("IBM SVC / Storwize V3700 / V7000: status and usage of MDisksGrps")
            ),
            "ibm_svc_system": use_new_service_name(Title("IBM SVC / V7000: system info")),
            "ibm_svc_systemstats_cache": use_new_service_name(
                Title("IBM SVC / V7000: cache usage in total")
            ),
            "ibm_svc_systemstats_disk_latency": use_new_service_name(
                Title("IBM SVC / V7000: latency for drives/MDisks/VDisks in total")
            ),
            "ibm_svc_systemstats_diskio": use_new_service_name(
                Title("IBM SVC / V7000: disk throughput for drives/MDisks/VDisks in total")
            ),
            "ibm_svc_systemstats_iops": use_new_service_name(
                Title("IBM SVC / V7000: I/O operations/sec for drives/MDisks/VDisks in total")
            ),
            "innovaphone_mem": use_new_service_name(Title("Innovaphone memory usage")),
            "innovaphone_temp": use_new_service_name(
                Title("Innovaphone gateway: current temperature")
            ),
            "juniper_mem": use_new_service_name(
                Title("Juniper memory usage (%(check)s)") % {"check": "juniper_mem"}
            ),
            "juniper_screenos_mem": use_new_service_name(
                Title("Juniper memory usage (%(check)s)") % {"check": "juniper_screenos_mem"}
            ),
            "juniper_trpz_mem": use_new_service_name(
                Title("Juniper memory usage (%(check)s)") % {"check": "juniper_trpz_mem"}
            ),
            "liebert_bat_temp": use_new_service_name(
                Title("Liebert UPS Device: Temperature sensor")
            ),
            "logwatch": use_new_service_name(Title("Check log files for relevant new messages")),
            "logwatch_groups": use_new_service_name(Title("Check log file groups")),
            "megaraid_pdisks": use_new_service_name(Title("LSI MegaRAID: Physical Disks")),
            "megaraid_ldisks": use_new_service_name(Title("LSI MegaRAID: Logical Disks")),
            "megaraid_bbu": use_new_service_name(Title("LSI MegaRAID: battery backup unit")),
            "mem_used": use_new_service_name(Title("Main memory usage (Unix / other devices)")),
            "mem_win": use_new_service_name(
                Title("Memory usage for %(os)s hosts") % {"os": "Windows"}
            ),
            "mknotifyd": use_new_service_name(Title("Notification spooler")),
            "mknotifyd_connection": use_new_service_name(Title("Notification spooler connection")),
            "mssql_backup": use_new_service_name(Title("MSSQL backup")),
            "mssql_blocked_sessions": use_new_service_name(Title("MSSQL blocked sessions")),
            "mssql_counters_cache_hits": use_new_service_name(Title("MSSQL cache hits")),
            "mssql_counters_file_sizes": use_new_service_name(Title("MSSQL file sizes")),
            "mssql_counters_locks": use_new_service_name(Title("MSSQL locks")),
            "mssql_counters_locks_per_batch": use_new_service_name(Title("MSSQL locks per batch")),
            "mssql_counters_pageactivity": use_new_service_name(Title("MSSQL page activity")),
            "mssql_counters_sqlstats": use_new_service_name(Title("MSSQL SQL stats")),
            "mssql_counters_transactions": use_new_service_name(Title("MSSQL transactions")),
            "mssql_databases": use_new_service_name(Title("MSSQL database")),
            "mssql_datafiles": use_new_service_name(Title("MSSQL datafile")),
            "mssql_tablespaces": use_new_service_name(Title("MSSQL tablespace")),
            "mssql_transactionlogs": use_new_service_name(Title("MSSQL transaction log")),
            "mssql_versions": use_new_service_name(Title("MSSQL version")),
            "netapp_ontap_volumes": use_new_service_name(
                Title("NetApp Volumes"),
                label=Label(
                    "Use the new service name. "
                    "Disabling this option does not work for services where the monitored SVM or volume names contain colons"
                ),
            ),
            "netapp_ontap_snapshots": use_new_service_name(
                Title("NetApp Snapshot Volumes"),
                label=Label(
                    "Use the new service name. "
                    "Disabling this option does not work for services where the monitored SVM or volume names contain colons"
                ),
            ),
            "netscaler_mem": use_new_service_name(Title("NetScaler memory usage")),
            "nullmailer_mailq": use_new_service_name(Title("Nullmailer: mail queue")),
            "prism_alerts": use_new_service_name(Title("Nutanix: Prism Alerts")),
            "prism_containers": use_new_service_name(Title("Nutanix: Containers")),
            "prism_info": use_new_service_name(Title("Nutanix: Prism Cluster")),
            "prism_storage_pools": use_new_service_name(Title("Nutanix: Storage Pools")),
            "nvidia_temp": use_new_service_name(Title("Temperatures of NVIDIA graphics card")),
            "postfix_mailq": use_new_service_name(Title("Postfix: mail queue")),
            "ps": use_new_service_name(Title("State and Count of Processes")),
            "qmail_stats": use_new_service_name(Title("Qmail: mail queue")),
            "raritan_emx": use_new_service_name(Title("Raritan EMX Rack: Temperature")),
            "raritan_pdu_inlet": use_new_service_name(Title("Raritan PDU: Input Phases")),
            "services": use_new_service_name(Title("Windows Services")),
            "solaris_mem": use_new_service_name(
                Title("Memory usage for %(os)s hosts") % {"os": "Solaris"}
            ),
            "sophos_memory": use_new_service_name(Title("Sophos Memory utilization")),
            "statgrab_mem": use_new_service_name(Title("Statgrab memory usage")),
            "tplink_mem": use_new_service_name(Title("TP Link: Used memory via SNMP")),
            "ups_bat_temp": use_new_service_name(Title("Generic UPS Device: Temperature sensor")),
            "ups_eaton_environment": use_new_service_name(
                Title("Eaton UPS: Temperature and humidity sensors")
            ),
            "vms_diskstat_df": use_new_service_name(Title("Disk space on OpenVMS")),
            "wmic_process": use_new_service_name(
                Title("Resource consumption of Windows processes")
            ),
            "zfsget": use_new_service_name(Title("Used space in ZFS pools and file systems")),
        },
    )


ConfigVariableUseNewDescriptionsFor = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="use_new_descriptions_for",
    form_spec=use_new_descriptions_for_form_spec,
)


ConfigVariableTCPConnectTimeout = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="tcp_connect_timeout",
    form_spec=lambda context: fs.Float(  # noqa: ARG005
        title=Title("Agent TCP connect timeout"),
        help_text=Help(
            "Timeout for TCP connect to agent in seconds. If the connection "
            "to the agent cannot be established within this time, it is considered to be unreachable. "
            "Note: This does <b>not</b> limit the time the agent needs to "
            "generate its output."
        ),
        unit_symbol="sec",
        custom_validate=[fs.validators.NumberInRange(min_value=1.0)],
    ),
)

ConfigVariableSimulationMode = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="simulation_mode",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Simulation mode"),
        label=Label("Run in simulation mode"),
        help_text=Help(
            "This boolean variable allows you to bring Checkmk into a dry run mode. "
            "No hosts will be contacted, no DNS lookups will take place and data is read "
            "from cache files that have been created during normal operation or have "
            "been copied here from another monitoring site."
        ),
    ),
)

ConfigVariableRestartLocking = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="restart_locking",
    form_spec=lambda context: SingleChoiceExtended[None | str](  # noqa: ARG005
        title=Title("Simultaneous activation of changes"),
        help_text=Help(
            "When two users simultaneously try to activate the changes then "
            "you can decide to abort with an error (default) or have the requests "
            "serialized. It is also possible - but not recommended - to turn "
            "off locking altogether."
        ),
        elements=[
            SingleChoiceElementExtended(name="abort", title=Title("Abort with an error")),
            SingleChoiceElementExtended(
                name="wait", title=Title("Wait until the other has finished")
            ),
            SingleChoiceElementExtended(name=None, title=Title("Disable locking")),
        ],
        prefill=fs.DefaultValue("abort"),
    ),
)

ConfigVariableDelayPrecompile = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="delay_precompile",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Delay precompiling of host checks"),
        label=Label("delay precompiling"),
        help_text=Help(
            "If you enable this option, then Checkmk will not directly Python-bytecompile "
            "all host checks when activating the configuration and restarting Nagios. "
            "Instead it will delay this to the first "
            "time the host is actually checked being by Nagios.<p>This reduces the time needed "
            "for the operation, but on the other hand will lead to a slightly higher load "
            "of Nagios for the first couple of minutes after the restart.</p>"
        ),
    ),
)

ConfigVariableClusterMaxCachefileAge = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="cluster_max_cachefile_age",
    form_spec=lambda context: fs.Integer(  # noqa: ARG005
        title=Title("Maximum cache file age for clusters"),
        label=Label("seconds"),
        help_text=Help(
            "The number of seconds a cache file may be old if Checkmk should "
            "use it instead of getting information from the target hosts while "
            "checking a cluster. Per default this is enabled and set to 90 seconds. "
            "If your check cycle is set to a larger value than one minute then "
            "you should increase this accordingly."
        ),
    ),
)

ConfigVariablePiggybackMaxCachefileAge = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="piggyback_max_cachefile_age",
    form_spec=lambda context: FSAge(  # noqa: ARG005
        title=Title("Maximum age for piggyback files"),
        help_text=Help(
            "The maximum age for piggyback data from another host to be valid for monitoring. "
            "Older files are deleted before processing them. Please make sure that this age is "
            "at least as large as you normal check interval for piggy hosts."
        ),
    ),
)

ConfigVariableCheckMKPerfdataWithTimes = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="check_mk_perfdata_with_times",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Checkmk with times metrics"),
        label=Label("Return process times within metrics"),
        help_text=Help(
            "Enabling this option results in additional metrics "
            "for the Checkmk output, giving information regarding the process times. "
            "It provides the following fields: user_time, system_time, children_user_time "
            "and children_system_time"
        ),
    ),
)

ConfigVariableUseDNSCache = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="use_dns_cache",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Use DNS lookup cache"),
        label=Label("Prevent DNS lookups by use of a cache file"),
        help_text=Help(
            "When this option is enabled (which is the default), then Checkmk tries to "
            "prevent IP address lookups during the configuration generation. This can speed "
            "up this process greatly when you have a larger number of hosts. The cache is stored "
            "in a simple file. Note: when the cache is enabled then changes of the IP address "
            "of a host in your name server will not be detected immediately. If you need an "
            "immediate update then simply disable the cache once, activate the changes and "
            "enabled it again. OMD based installations automatically update the cache once "
            "a day."
        ),
    ),
)


def _snmp_backend_choices(edition: Edition) -> list[fs.SingleChoiceElement]:
    """Offer the backends this installation can actually provide

    We would rather discover the available backends (as the fetchers do) than
    dispatch on the edition here, but that would mean a dependency of the GUI on
    the check engine, which we do not want at the moment.
    """
    classic = fs.SingleChoiceElement(name="classic", title=Title("Use classic SNMP backend"))
    inline = fs.SingleChoiceElement(name="inline", title=Title("Use inline SNMP backend"))
    return [classic] if edition is Edition.COMMUNITY else [inline, classic]


def _transform_snmp_backend_from_valuespec(
    backend: SNMPBackendEnum,
) -> Literal["classic", "inline"]:
    match backend:
        case SNMPBackendEnum.CLASSIC:
            return "classic"
        case SNMPBackendEnum.INLINE:
            return "inline"
        case _:
            raise MKConfigError("SNMPBackendEnum %r not implemented" % backend)


def _migrate_snmp_backend_default(value: object) -> Literal["classic", "inline"]:
    return _transform_snmp_backend_from_valuespec(_transform_snmp_backend_hosts_to_valuespec(value))


ConfigVariableChooseSNMPBackend = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="snmp_backend_default",
    form_spec=lambda context: fs.SingleChoice(
        title=Title("Choose SNMP backend"),
        elements=_snmp_backend_choices(context.edition_of_local_site),
        help_text=Help(
            "The SNMP backend to use for all SNMP hosts. The classic backend uses command line calls of Net-SNMP tools like snmpget or snmpwalk to gather SNMP information, executing a new command line program for each request. The inline backend, which is shipped in the commercial editions, calls the respective libraries directly via their Python bindings instead. This increases the performance of SNMP checks in a significant way, especially in large installations. Only the backends this installation provides are offered here. You can override this setting for individual hosts with the ruleset 'Hosts using a specific SNMP Backend'."
        ),
        prefill=fs.DefaultValue("classic"),
        migrate=_migrate_snmp_backend_default,
    ),
)

ConfigVariableSNMPwalkDownloadTimeout = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainGUI,
    ident="snmp_walk_download_timeout",
    form_spec=lambda context: FSAge(  # noqa: ARG005
        title=Title("SNMP walk download timeout"),
        help_text=Help(
            "This configuration option sets the timeout used when downloading "
            "SNMP walks via the user interface."
        ),
        custom_validate=[fs.validators.NumberInRange(min_value=1)],
    ),
)


def _http_proxies_from_disk(value: object) -> list[object]:
    assert isinstance(value, dict)
    return list(value.values())


def _http_proxies_to_disk(value: object) -> dict[str, object]:
    assert isinstance(value, list)
    return {proxy["ident"]: proxy for proxy in value}


ConfigVariableHTTPProxies = ConfigVariable(
    group=ConfigVariableGroupCheckExecution,
    primary_domain=ConfigDomainCore,
    ident="http_proxies",
    form_spec=lambda context: TransformDataForLegacyFormatOrRecomposeFunction(  # noqa: ARG005
        wrapped_form_spec=fs.List(
            title=Title("HTTP proxies"),
            help_text=Help(
                "Use this option to configure one or several proxy servers that can then be "
                "used in different places to establish connections to services using these "
                "HTTP proxies."
            ),
            element_template=fs.Dictionary(
                title=Title("HTTP proxy"),
                elements={
                    "ident": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(
                            title=Title("Unique ID"),
                            help_text=Help(
                                "The ID must be a unique text. It will be used as an internal key "
                                "when objects refer to this object."
                            ),
                            custom_validate=id_validators(),
                        ),
                    ),
                    "title": fs.DictElement(
                        required=True,
                        parameter_form=fs.String(
                            title=Title("Title"),
                            help_text=Help(
                                "The title of the HTTP proxy. It will be used as display name."
                            ),
                            custom_validate=[fs.validators.LengthInRange(min_value=1)],
                        ),
                    ),
                    "proxy_config": fs.DictElement(
                        required=True,
                        parameter_form=http_proxy_input_form_spec(),
                    ),
                },
            ),
            editable_order=False,
            custom_validate=[_validate_proxies],
        ),
        from_disk=_http_proxies_from_disk,
        to_disk=_http_proxies_to_disk,
    ),
)


def _validate_proxies(value: Sequence[Mapping[str, object]]) -> None:
    seen_idents, seen_titles = [], []
    for http_proxy in value:
        if http_proxy["ident"] in seen_idents:
            raise fs.validators.ValidationError(
                Message("Found multiple proxies using the ID '%(ident)s'")
                % {"ident": str(http_proxy["ident"])}
            )
        seen_idents.append(http_proxy["ident"])

        if http_proxy["title"] in seen_titles:
            raise fs.validators.ValidationError(
                Message("Found multiple proxies using the title '%(title)s'")
                % {"title": str(http_proxy["title"])}
            )
        seen_titles.append(http_proxy["title"])


ConfigVariableGroupServiceDiscovery = ConfigVariableGroup(
    title=_l("Service discovery"),
    sort_index=4,
    icon=IconNames.service_discovery,
    description=_l(
        "Configures service discovery behavior - how often it runs and how results are treated"
    ),
)


ConfigVariableInventoryCheckInterval = ConfigVariable(
    group=ConfigVariableGroupServiceDiscovery,
    primary_domain=ConfigDomainCore,
    ident="inventory_check_interval",
    form_spec=lambda context: OptionalChoice(  # noqa: ARG005
        title=Title("Enable regular service discovery checks (deprecated)"),
        help_text=Help(
            "If enabled, Checkmk will create one additional service per host "
            "that does a regular check, if the service discovery would find new services "
            "currently un-monitored. <b>Note:</b> This option is deprecated and has been "
            "replaced by the rule set <a href='%(url)s'>Periodic Service Discovery</a>, "
            "which allows a per-host configuration and additional features such as "
            "automatic rediscovery. Rules in that rule set will override the global "
            "settings done here."
        )
        % {"url": "wato.py?mode=edit_ruleset&varname=periodic_discovery"},
        parameter_form=fs.Integer(
            title=Title("Perform service discovery check every"),
            unit_symbol=_("minutes"),
            prefill=fs.DefaultValue(720),
            custom_validate=[fs.validators.NumberInRange(min_value=1)],
        ),
    ),
)

ConfigVariableInventoryCheckSeverity = ConfigVariable(
    group=ConfigVariableGroupServiceDiscovery,
    primary_domain=ConfigDomainCore,
    ident="inventory_check_severity",
    form_spec=lambda context: SingleChoiceExtended[int](  # noqa: ARG005
        title=Title("Severity of failed service discovery check"),
        help_text=Help(
            "Please select which alarm state the service discovery check services "
            "shall assume in case that un-monitored services are found."
        ),
        elements=[
            SingleChoiceElementExtended(name=0, title=Title("OK - do not alert, just display")),
            SingleChoiceElementExtended(name=1, title=Title("Warning")),
            SingleChoiceElementExtended(name=2, title=Title("Critical")),
            SingleChoiceElementExtended(name=3, title=Title("Unknown")),
        ],
        prefill=fs.DefaultValue(0),
    ),
)

ConfigVariableInventoryCheckAutotrigger = ConfigVariable(
    group=ConfigVariableGroupServiceDiscovery,
    primary_domain=ConfigDomainCore,
    ident="inventory_check_autotrigger",
    form_spec=lambda context: fs.BooleanChoice(  # noqa: ARG005
        title=Title("Service discovery triggers service discovery check"),
        label=Label(
            "Automatically schedule service discovery check after service configuration changes"
        ),
        help_text=Help(
            "When this option is enabled then after each change of the service "
            "configuration of a host via Setup - may it be via manual changes or a bulk "
            "discovery - the service discovery check is automatically rescheduled in order "
            "to reflect the new service state correctly immediately."
        ),
    ),
)

# .
#   .--Rulesets------------------------------------------------------------.
#   |                ____        _                _                        |
#   |               |  _ \ _   _| | ___  ___  ___| |_ ___                  |
#   |               | |_) | | | | |/ _ \/ __|/ _ \ __/ __|                 |
#   |               |  _ <| |_| | |  __/\__ \  __/ |_\__ \                 |
#   |               |_| \_\\__,_|_|\___||___/\___|\__|___/                 |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | Rulesets for hosts and services except check parameter rules.        |
#   '----------------------------------------------------------------------'


def _valuespec_host_groups() -> ElementSelection:
    return HostGroupSelection(
        title=_("Assignment of hosts to host groups"),
        help=_(
            "Hosts can be grouped together into host groups. The most common use case "
            "is to put hosts which belong together in a host group to make it possible "
            "to get them listed together in the status GUI."
        ),
    )


HostGroupsRulespec = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    match_type="all",
    name="host_groups",
    valuespec=_valuespec_host_groups,
)


def _valuespec_service_groups() -> ElementSelection:
    return ServiceGroupSelection(
        title=_("Assignment of services to service groups"),
    )


ServiceGroupsRulespec = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="all",
    name="service_groups",
    valuespec=_valuespec_service_groups,
)


def _valuespec_host_contactgroups() -> ElementSelection:
    return ContactGroupSelection(
        title=_("Assignment of hosts to contact groups"),
    )


HostContactGroupsRulespec = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    match_type="all",
    name="host_contactgroups",
    valuespec=_valuespec_host_contactgroups,
)


def _valuespec_service_contactgroups() -> ElementSelection:
    return ContactGroupSelection(
        title=_("Assignment of services to contact groups"),
    )


ServiceContactgroups = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="all",
    name="service_contactgroups",
    valuespec=_valuespec_service_contactgroups,
)


def _valuespec_extra_service_conf_max_check_attempts() -> Integer:
    return Integer(
        title=_("Maximum number of check attempts for service"),
        help=_(
            "The maximum number of failed checks until a service problem state will "
            "be considered as <u>hard</u>. Only hard state trigger notifications. "
        ),
        minvalue=1,
    )


ExtraServiceConfMaxCheckAttempts = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("max_check_attempts"),
    valuespec=_valuespec_extra_service_conf_max_check_attempts,
)


def _valuespec_extra_service_conf_check_interval() -> Transform:
    return Transform(
        valuespec=Age(minvalue=1, default_value=60),
        to_valuespec=lambda v: int(v * 60),
        from_valuespec=lambda v: float(v) / 60.0,
        title=_("Normal check interval for service checks"),
        help=_(
            "Checkmk usually uses an interval of one minute for the active Checkmk "
            "check and for legacy checks. Here you can specify a larger interval. Please "
            "note, that this setting only applies to active checks (those with the "
            "reschedule button). If you want to change the check interval of "
            "the 'Check_MK' service only, specify <tt><b>Check_MK$</b></tt> in the list "
            "of services."
        ),
    )


ExtraServiceConfCheckInterval = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("check_interval"),
    valuespec=_valuespec_extra_service_conf_check_interval,
)


def _valuespec_extra_service_conf_retry_interval() -> Transform:
    return Transform(
        valuespec=Age(minvalue=1, default_value=60),
        to_valuespec=lambda v: int(v * 60),
        from_valuespec=lambda v: float(v) / 60.0,
        title=_("Retry check interval for service checks"),
        help=_(
            "This setting is relevant if you have set the maximum number of check "
            "attempts to a number greater than one. In case a service check is not OK "
            "and the maximum number of check attempts is not yet reached, it will be "
            "rescheduled with this interval. The retry interval is usually set to a smaller "
            "value than the normal interval.<br><br>This setting only applies to "
            "active checks."
        ),
    )


ExtraServiceConfRetryInterval = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("retry_interval"),
    valuespec=_valuespec_extra_service_conf_retry_interval,
)


def _valuespec_extra_service_conf_check_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Check period for active services"),
        help=_(
            "If you specify a check period for a service then active checks "
            "of that service will only be done in that period. Please note, that the "
            "checks driven by Checkmk are passive checks and are not affected by this "
            "rule. You can use the rule for the active Checkmk check, however."
        ),
    )


ExtraServiceConfCheckPeriod = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("check_period"),
    valuespec=_valuespec_extra_service_conf_check_period,
)


def _valuespec_check_periods() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Check period for passive Checkmk services"),
        help=_(
            "If you specify a check period for a 'Check_MK' service then "
            "results will be processed only within this period."
        ),
    )


CheckPeriods = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name="check_periods",
    valuespec=_valuespec_check_periods,
)


def _valuespec_extra_service_conf_process_perf_data() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable processing of metrics for services"),
        help=_(
            "This setting allows you to completely disable the processing of metrics for a service."
        ),
        choices=[
            ("1", _("Enable processing of metrics")),
            ("0", _("Disable processing of metrics")),
        ],
    )


ExtraServiceConfProcessPerfData = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("process_perf_data"),
    valuespec=_valuespec_extra_service_conf_process_perf_data,
)


def _valuespec_extra_service_conf_passive_checks_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable passive checks for services"),
        help=_(
            "This setting allows you to disable the processing of passive check results for a "
            "service."
        ),
        choices=[
            ("1", _("Enable processing of passive check results")),
            ("0", _("Disable processing of passive check results")),
        ],
    )


ExtraServiceConfPassiveChecksEnabled = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("passive_checks_enabled"),
    valuespec=_valuespec_extra_service_conf_passive_checks_enabled,
)


def _valuespec_extra_service_conf_active_checks_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable active checks for services (Nagios core)"),
        help=_(
            "This setting allows you to disable or enable active checks for a service. The "
            "rule only works when the Nagios core is used. If the Checkmk Micro Core is "
            "used, this rule has no effect at all."
        ),
        choices=[("1", _("Enable active checks")), ("0", _("Disable active checks"))],
    )


ExtraServiceConfActiveChecksEnabled = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationServiceChecks,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("active_checks_enabled"),
    valuespec=_valuespec_extra_service_conf_active_checks_enabled,
)


def _valuespec_extra_host_conf_max_check_attempts() -> Integer:
    return Integer(
        title=_("Maximum number of check attempts for host"),
        help=_(
            "The maximum number of failed host checks until the host will be considered "
            "in a hard down state"
        ),
        minvalue=1,
    )


ExtraHostConfMaxCheckAttempts = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesHostChecks,
    name=RuleGroup.ExtraHostConf("max_check_attempts"),
    valuespec=_valuespec_extra_host_conf_max_check_attempts,
)


def _default_check_interval() -> int:
    return 6 if ConfigDomainOMD().default_globals()["site_core"] == "cmc" else 60


def _valuespec_extra_host_conf_check_interval() -> Transform:
    return Transform(
        valuespec=Age(minvalue=1, default_value=_default_check_interval()),
        to_valuespec=lambda v: int(v * 60),
        from_valuespec=lambda v: float(v) / 60.0,
        title=_("Normal check interval for host checks"),
        help=_(
            "The default interval is set to 6 seconds for Smart Ping and one minute for all other. Here you can specify a larger "
            "interval. The host is contacted in this interval on a regular base. The host "
            "check is also executed when a problematic service state is detected to check "
            "whether or not the service problem is resulting from a host problem."
        ),
    )


ExtraHostConfCheckInterval = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesHostChecks,
    name=RuleGroup.ExtraHostConf("check_interval"),
    valuespec=_valuespec_extra_host_conf_check_interval,
)


def _valuespec_extra_host_conf_retry_interval() -> Transform:
    return Transform(
        valuespec=Age(minvalue=1, default_value=_default_check_interval()),
        to_valuespec=lambda v: int(v * 60),
        from_valuespec=lambda v: float(v) / 60.0,
        title=_("Retry check interval for host checks"),
        help=_(
            "This setting is relevant if you have set the maximum number of check "
            "attempts to a number greater than one. In case of a host check not being UP "
            "and the maximum number of check attempts not yet being reached, it will be "
            "rescheduled with this interval. The retry interval is usually set to a smaller "
            "value than the normal interval. The default is 6 seconds for Smart Ping and 60 seconds for all other."
        ),
    )


ExtraHostConfRetryInterval = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesHostChecks,
    name=RuleGroup.ExtraHostConf("retry_interval"),
    valuespec=_valuespec_extra_host_conf_retry_interval,
)


def _valuespec_extra_host_conf_check_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Check period for hosts"),
        help=_(
            "If you specify a check period for a host then active checks of that "
            "host will only take place within that period. In the rest of the time "
            "the state of the host will stay at its last status."
        ),
    )


ExtraHostConfCheckPeriod = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesHostChecks,
    name=RuleGroup.ExtraHostConf("check_period"),
    valuespec=_valuespec_extra_host_conf_check_period,
)


def _host_check_commands_host_check_command_choices(
    edition: Edition,
) -> list[CascadingDropdownChoice]:
    choices: list[CascadingDropdownChoice] = [
        ("ping", _("Ping (active check with ICMP echo request)")),
        ("smart", _("Smart Ping (only with Checkmk Micro Core)")),
        (
            "tcp",
            _("TCP Connect"),
            NetworkPort(label=_("to port:"), minvalue=1, maxvalue=65535, default_value=80),
        ),
        ("ok", _("Always assume host to be up")),
        ("agent", _("Use the state of the Check_MK service")),
        (
            "service",
            _("Use the status of the service..."),
            TextInput(
                size=45,
                allow_empty=False,
                help=_(
                    "You can use the macro <tt>$HOSTNAME$</tt> here. "
                    "It will be replaced with the name of the current host."
                ),
            ),
        ),
    ]
    if edition is Edition.CLOUD:
        return choices

    choices.append(
        (
            "custom",
            _("Use a custom check plug-in..."),
            PluginCommandLine(read_only=not user.may("wato.add_or_modify_executables")),
        )
    )
    return choices


def PluginCommandLine(read_only: bool = False) -> ValueSpec:
    def _validate_custom_check_command_line(value: str, varprefix: str) -> None:
        if read_only:
            raise MKUserError(
                varprefix,
                _("You are not allowed to change the command line of a custom check plug-in."),
            )
        if "--pwstore=" in value:
            raise MKUserError(
                varprefix, _("You are not allowed to use passwords from the password store here.")
            )

    return TextInput(
        title=_("Command line"),
        help=_(
            "Please enter the complete shell command including path name and arguments to execute. "
            "If the plug-in you want to execute is located in either <tt>~/local/lib/nagios/plugins</tt> "
            "or <tt>~/lib/nagios/plugins</tt> within your site directory, you can strip the path name and "
            "just configure the plug-in file name as command <tt>check_foobar</tt>."
        )
        + monitoring_macro_help(),
        size="max",
        read_only=read_only,
        validate=_validate_custom_check_command_line,
    )


def monitoring_macro_help() -> str:
    return " " + _(
        "You can use monitoring macros here. The most important are: "
        "<ul>"
        "<li><tt>$HOSTADDRESS$</tt>: The IP address of the host</li>"
        "<li><tt>$HOSTNAME$</tt>: The name of the host</li>"
        "<li><tt>$_HOSTTAGS$</tt>: List of host tags</li>"
        "<li><tt>$_HOSTADDRESS_4$</tt>: The IPv4 address of the host</li>"
        "<li><tt>$_HOSTADDRESS_6$</tt>: The IPv6 address of the host</li>"
        "<li><tt>$_HOSTADDRESS_FAMILY$</tt>: The primary address family of the host</li>"
        "</ul>"
        "All custom attributes defined for the host are available as <tt>$_HOST[VARNAME]$</tt>. "
        "Replace <tt>[VARNAME]</tt> with the <i>upper case</i> name of your variable. "
        "For example, a host attribute named <tt>foo</tt> with the value <tt>bar</tt> would result in "
        "the macro <tt>$_HOSTFOO$</tt> being replaced with <tt>bar</tt> "
    )


def _valuespec_host_check_commands(edition: Edition) -> CascadingDropdown:
    return CascadingDropdown(
        title=_("Host check command"),
        help=_(
            "Usually Checkmk uses a series of ping (ICMP echo request) in order to determine "
            "whether a host is up. In some cases this is not possible, however. With this rule "
            "you can specify an alternative way of determining the host's state."
        )
        + _(
            "The option to use a custom command can only be configured with the permission "
            '"Can add or modify executables".'
        ),
        choices=lambda: _host_check_commands_host_check_command_choices(edition),
        default_value=(
            "smart" if ConfigDomainOMD().default_globals()["site_core"] == "cmc" else "ping"
        ),
        orientation="horizontal",
    )


def HostCheckCommands(edition: Edition) -> HostRulespec:
    return HostRulespec(
        group=RulespecGroupHostsMonitoringRulesHostChecks,
        name="host_check_commands",
        valuespec=lambda: _valuespec_host_check_commands(edition),
    )


def _valuespec_extra_host_conf_notifications_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable notifications for hosts"),
        help=_(
            "This setting allows you to disable notifications about problems of a "
            "host completely. Per default all notifications are enabled. Sometimes "
            "it is more convenient to just disable notifications then to remove a "
            "host completely from the monitoring. Note: this setting has no effect "
            "on the notifications of service problems of a host."
        ),
        choices=[
            ("1", _("Enable host notifications")),
            ("0", _("Disable host notifications")),
        ],
    )


ExtraHostConfNotificationsEnabled = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("notifications_enabled"),
    valuespec=_valuespec_extra_host_conf_notifications_enabled,
)


def _valuespec_extra_service_conf_notifications_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable notifications for services"),
        help=_(
            "This setting allows you to disable notifications about problems of a "
            "service completely. Per default all notifications are enabled."
        ),
        choices=[
            ("1", _("Enable service notifications")),
            ("0", _("Disable service notifications")),
        ],
    )


ExtraServiceConfNotificationsEnabled = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("notifications_enabled"),
    valuespec=_valuespec_extra_service_conf_notifications_enabled,
)


def _valuespec_extra_host_conf_notification_options() -> Transform:
    return Transform(
        valuespec=ListChoice(
            choices=[
                ("d", _("Host goes down")),
                ("u", _("Host becomes unreachable")),
                ("r", _("Host goes up again")),
                ("f", _("Start or end of flapping state")),
                ("s", _("Start or end of a scheduled downtime")),
            ],
            default_value=["d", "r", "f", "s"],
        ),
        title=_("Notified events for hosts"),
        help=_(
            "This rule set allows you to restrict notifications of host problems to certain "
            "states, e.g. only notify on DOWN, but not on UNREACHABLE. Please select the types "
            "of events that should initiate notifications. Please note that several other "
            "filters must also be passed in order for notifications to finally be sent.<br><br>"
            "Please note: There is a difference between the Checkmk Micro Core and Nagios when you have "
            "a host that has no matching rule in this rule set. In this case the Checkmk Micro Core will "
            "not send out UNREACHABLE notifications while the Nagios core would send out "
            "UNREACHABLE notifications. To align this behavior, create a rule matching "
            "all your hosts and configure it to either send UNREACHABLE notifications or not."
        ),
        to_valuespec=lambda x: x != "n" and x.split(",") or [],
        from_valuespec=lambda x: ",".join(x) or "n",
    )


ExtraHostConfNotificationOptions = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("notification_options"),
    valuespec=_valuespec_extra_host_conf_notification_options,
)


def _valuespec_extra_service_conf_notification_options() -> Transform:
    return Transform(
        valuespec=ListChoice(
            choices=[
                ("w", _("Service goes into WARNING state")),
                ("u", _("Service goes into UNKNOWN state")),
                ("c", _("Service goes into CRITICAL state")),
                ("r", _("Service recovers to OK")),
                ("f", _("Start or end of flapping state")),
                ("s", _("Start or end of a scheduled downtime")),
            ],
            default_value=["w", "u", "c", "r", "f", "s"],
        ),
        title=_("Notified events for services"),
        help=_(
            "This rule set allows you to restrict notifications of service problems to certain "
            "states, e.g. only notify on CRIT, but not on WARN. Please select the types "
            "of events that should initiate notifications. Please note that several other "
            "filters must also be passed in order for notifications to finally be sent out."
        ),
        to_valuespec=lambda x: x != "n" and x.split(",") or [],
        from_valuespec=lambda x: ",".join(x) or "n",
    )


ExtraServiceConfNotificationOptions = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("notification_options"),
    valuespec=_valuespec_extra_service_conf_notification_options,
)


def _valuespec_extra_host_conf_notification_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Notification period for hosts"),
        help=_(
            "If you specify a notification period for a host then notifications "
            "about problems of that host (not of its services!) will only be sent "
            "if those problems occur within the notification period. Also you can "
            "filter out problems in the problems views for objects not being in "
            "their notification period (you can think of the notification period "
            "as the 'service time')."
        ),
    )


ExtraHostConfNotificationPeriod = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("notification_period"),
    valuespec=_valuespec_extra_host_conf_notification_period,
)


def _valuespec_extra_service_conf_notification_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Notification period for services"),
        help=_(
            "If you specify a notification period for a service then notifications "
            "about that service will only be sent "
            "if those problems occur within the notification period. Also you can "
            "filter out problems in the problems views for objects not being in "
            "their notification period (you can think of the notification period "
            "as the 'service time')."
        ),
    )


ExtraServiceConfNotificationPeriod = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("notification_period"),
    valuespec=_valuespec_extra_service_conf_notification_period,
)


def transform_float_minutes_to_age(float_minutes: float) -> int:
    return int(float_minutes * 60)


def transform_age_to_float_minutes(age: int) -> float:
    return float(age) / 60.0


def _valuespec_extra_host_conf_first_notification_delay() -> Transform:
    return Transform(
        valuespec=Age(
            minvalue=0,
            default_value=300,
            label=_("Delay:"),
            title=_("Delay host notifications"),
            help=_(
                "This setting delays notifications about host problems by the "
                "specified amount of time. If the host is up again within that "
                "time, no notification will be sent out."
            ),
        ),
        to_valuespec=transform_float_minutes_to_age,
        from_valuespec=transform_age_to_float_minutes,
    )


ExtraHostConfFirstNotificationDelay = HostRulespec(
    factory_default=0.0,
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("first_notification_delay"),
    valuespec=_valuespec_extra_host_conf_first_notification_delay,
)


def _valuespec_extra_service_conf_first_notification_delay() -> Transform:
    return Transform(
        valuespec=Age(
            minvalue=0,
            default_value=300,
            label=_("Delay:"),
            title=_("Delay service notifications"),
            help=_(
                "This setting delays notifications about service problems by the "
                "specified amount of time. If the service is OK again within that "
                "time, no notification will be sent out."
            ),
        ),
        to_valuespec=transform_float_minutes_to_age,
        from_valuespec=transform_age_to_float_minutes,
    )


ExtraServiceConfFirstNotificationDelay = ServiceRulespec(
    factory_default=0.0,
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("first_notification_delay"),
    valuespec=_valuespec_extra_service_conf_first_notification_delay,
)


def _valuespec_extra_host_conf_notification_interval() -> Migrate:
    return Migrate(
        Optional(
            valuespec=Float(
                size=7,
                minvalue=0.05,
                default_value=120.0,
                label=_("Interval:"),
                unit=_("minutes"),
            ),
            title=_("Periodic notifications during host problems"),
            help=_(
                "If you enable periodic notifications, then during a problem state "
                "of the host notifications will be sent out in regular intervals "
                "until the problem is acknowledged."
            ),
            label=_("Enable periodic notifications"),
            none_label=_("disabled"),
        ),
        # We used 0.0 instead of None in the past to signal "no periodic host notifications".
        migrate=lambda x: x if x else None,
    )


ExtraHostConfNotificationInterval = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("notification_interval"),
    valuespec=_valuespec_extra_host_conf_notification_interval,
)


def _valuespec_extra_service_conf_notification_interval() -> Migrate:
    return Migrate(
        Optional(
            valuespec=Float(
                size=7,
                minvalue=0.05,
                default_value=120.0,
                label=_("Interval:"),
                unit=_("minutes"),
            ),
            title=_("Periodic notifications during service problems"),
            help=_(
                "If you enable periodic notifications, then during a problem state "
                "of the service notifications will be sent out in regular intervals "
                "until the problem is acknowledged."
            ),
            label=_("Enable periodic notifications"),
            none_label=_("disabled"),
        ),
        # We used 0.0 instead of None in the past to signal "no periodic service notifications".
        migrate=lambda x: x if x else None,
    )


ExtraServiceConfNotificationInterval = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("notification_interval"),
    valuespec=_valuespec_extra_service_conf_notification_interval,
)


def _valuespec_extra_host_conf_flap_detection_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable flapping detection for hosts"),
        help=_("This setting allows you to disable the flapping detection for a host completely."),
        choices=[
            ("1", _("Enable flap detection")),
            ("0", _("Disable flap detection")),
        ],
    )


ExtraHostConfFlapDetectionEnabled = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesNotifications,
    name=RuleGroup.ExtraHostConf("flap_detection_enabled"),
    valuespec=_valuespec_extra_host_conf_flap_detection_enabled,
)


def _valuespec_extra_service_conf_flap_detection_enabled() -> DropdownChoice:
    return DropdownChoice(
        title=_("Enable/disable flapping detection for services"),
        help=_(
            "This setting allows you to disable the flapping detection for a service completely."
        ),
        choices=[
            ("1", _("Enable flap detection")),
            ("0", _("Disable flap detection")),
        ],
    )


ExtraServiceConfFlapDetectionEnabled = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationNotifications,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("flap_detection_enabled"),
    valuespec=_valuespec_extra_service_conf_flap_detection_enabled,
)


class RulespecGroupMonitoringConfigurationInventoryAndCMK(RulespecSubGroup):
    @property
    @override
    def main_group(self) -> type[RulespecGroup]:
        return RulespecGroupDiscoveryCheckParameters

    @property
    @override
    def sub_group_name(self) -> str:
        return "inventory_and_check_mk_settings"

    @property
    @override
    def title(self) -> str:
        return _("Discovery and Checkmk settings")


def _help_only_hosts() -> str:
    return _(
        "By adding rules to this rule set, you can define a subset of your hosts "
        "to be actually monitored. As long as the rule set is empty "
        "all configured hosts will be monitored. As soon as you add at least one "
        "rule, only hosts with a matching rule will be monitored."
    )


OnlyHosts = BinaryHostRulespec(
    group=RulespecGroupHostsMonitoringRulesHostChecks,
    help_func=_help_only_hosts,
    is_optional=True,
    name="only_hosts",
    title=lambda: _("Hosts to be monitored"),
)


def _help_ignored_services() -> str:
    return _(
        "Services that are declared as <u>disabled</u> by this rule set will not be added "
        "to a host during discovery (automatic service detection). Services that already "
        "exist will continued to be monitored but be marked as obsolete in the service "
        "list of a host."
    )


IgnoredServices = BinaryServiceRulespec(
    group=RulespecGroupMonitoringConfigurationInventoryAndCMK,
    help_func=_help_ignored_services,
    item_type="service",
    name="ignored_services",
    title=lambda: _("Disabled services"),
)


def _valuespec_ignored_checks() -> Transform:
    return CheckPluginSelection(
        title=_("Disabled checks"),
        help_=_(
            "This rule set is similar to 'Disabled services', but selects checks to be disabled "
            "by their <b>type</b>. This allows you to disable certain technical implementations "
            "such as file system checks via SNMP on hosts that also have the Checkmk agent "
            "installed."
        ),
    )


IgnoredChecks = HostRulespec(
    group=RulespecGroupMonitoringConfigurationInventoryAndCMK,
    name="ignored_checks",
    valuespec=_valuespec_ignored_checks,
)


def _from_periodic_service_discovery_config(values: dict | None) -> dict | None:
    if not values:
        return values

    values = _fix_values_from_analyse_service_automation(values)

    if "severity_changed_service_labels" not in values:
        values["severity_changed_service_labels"] = 0

    if "severity_changed_service_params" not in values:
        values["severity_changed_service_params"] = 0

    return values


def _valuespec_periodic_discovery() -> Transform:
    return Transform(
        valuespec=Alternative(
            title=_("Periodic service discovery"),
            default_value={
                "check_interval": 2 * 60,
                "severity_unmonitored": 1,
                "severity_changed_service_labels": 0,
                "severity_changed_service_params": 0,
                "severity_vanished": 0,
                "severity_new_host_label": 1,
            },
            elements=[
                FixedValue(
                    value=None,
                    title=_("Do not perform periodic service discovery check"),
                    totext="",
                ),
                _vs_periodic_discovery(),
            ],
        ),
        to_valuespec=_from_periodic_service_discovery_config,
    )


_MAP_FROM_ANALYSE_SERVICE_KEYS = {
    "severity_new_services": "severity_unmonitored",
    "severity_vanished_services": "severity_vanished",
    "severity_new_host_labels": "severity_new_host_label",
    "rediscovery": "inventory_rediscovery",
}


def _fix_values_from_analyse_service_automation(values: dict) -> dict:
    # be able to render what we get from the analyse-service automation.
    return {
        _MAP_FROM_ANALYSE_SERVICE_KEYS.get(k, k): v
        for k, v in values.items()
        # skip falsy redicovery
        if k != "rediscovery" or v
    }


def _vs_periodic_discovery() -> Dictionary:
    return Dictionary(
        title=_("Perform periodic service discovery check"),
        help=_(
            "If enabled, Checkmk will create one additional service per host "
            "that does a periodic check, if the service discovery would find new services "
            "that are currently not monitored."
        ),
        elements=[
            (
                "check_interval",
                Transform(
                    valuespec=Age(
                        minvalue=1,
                        display=["days", "hours", "minutes"],
                    ),
                    to_valuespec=lambda v: int(v * 60),
                    from_valuespec=lambda v: float(v) / 60.0,
                    title=_("Perform service discovery every"),
                ),
            ),
            (
                "severity_unmonitored",
                DropdownChoice(
                    title=_("Severity of unmonitored services"),
                    help=_(
                        "Please select which alarm state the service discovery check services "
                        "shall assume in case that un-monitored services are found."
                    ),
                    choices=[
                        (0, _("OK - do not alert, just display")),
                        (1, _("Warning")),
                        (2, _("Critical")),
                        (3, _("Unknown")),
                    ],
                ),
            ),
            (
                "severity_vanished",
                DropdownChoice(
                    title=_("Severity of vanished services"),
                    help=_(
                        "Please select which alarm state the service discovery check services "
                        "shall assume in case that non-existing services are being monitored."
                    ),
                    choices=[
                        (0, _("OK - do not alert, just display")),
                        (1, _("Warning")),
                        (2, _("Critical")),
                        (3, _("Unknown")),
                    ],
                ),
            ),
            (
                "severity_changed_service_labels",
                DropdownChoice(
                    title=_("Severity of services with changed labels"),
                    help=_(
                        "Please select which alarm state the service discovery check services "
                        "shall assume in case that labels of services have changed."
                    ),
                    choices=[
                        (0, _("OK - do not alert, just display")),
                        (1, _("Warning")),
                        (2, _("Critical")),
                        (3, _("Unknown")),
                    ],
                ),
            ),
            (
                "severity_changed_service_params",
                DropdownChoice(
                    title=_("Severity of services with changed parameters"),
                    help=_(
                        "Please select which alarm state the service discovery check services "
                        "shall assume in case that parameters of services have changed."
                    ),
                    choices=[
                        (0, _("OK - do not alert, just display")),
                        (1, _("Warning")),
                        (2, _("Critical")),
                        (3, _("Unknown")),
                    ],
                ),
            ),
            (
                "severity_new_host_label",
                DropdownChoice(
                    title=_("Severity of new host labels"),
                    help=_(
                        "Please select which state the service discovery check services "
                        "shall assume in case that new host labels are found."
                    ),
                    choices=[
                        (0, _("OK - do not alert, just display")),
                        (1, _("Warning")),
                        (2, _("Critical")),
                        (3, _("Unknown")),
                    ],
                ),
            ),
            ("inventory_rediscovery", _valuespec_automatic_rediscover_parameters()),
        ],
        optional_keys=["inventory_rediscovery"],
        ignored_keys=["inventory_check_do_scan", "commandline_only"],
    )


def _valuespec_automatic_rediscover_parameters() -> Dictionary:
    return Dictionary(
        title=_("Automatically update service configuration"),
        help=_(
            "If active the check will not only notify about un-monitored services, "
            "it will also automatically add/remove them as necessary."
        ),
        elements=[
            (
                "mode",
                Migrate(
                    migrate=_migrate_automatic_rediscover_parameters,
                    valuespec=CascadingDropdown(
                        title=_("Parameters"),
                        sorted=False,
                        default_value=(
                            "custom",
                            {
                                "add_new_services": False,
                                "remove_vanished_services": False,
                                "update_changed_service_labels": False,
                                "update_changed_service_parameters": False,
                                "update_host_labels": True,
                            },
                        ),
                        choices=[
                            (
                                "update_everything",
                                _("Refresh all services and host labels (tabula rasa)"),
                                FixedValue(
                                    value={
                                        "add_new_services": True,
                                        "remove_vanished_services": True,
                                        "update_changed_service_labels": True,
                                        "update_changed_service_parameters": True,
                                        "update_host_labels": True,
                                    },
                                    title=_("Refresh all services and host labels (tabula rasa)"),
                                    totext="",
                                ),
                            ),
                            (
                                "custom",
                                _("Custom service configuration update"),
                                Migrate(
                                    migrate=_migrate_custom_service_configuration_update,
                                    valuespec=Dictionary(
                                        elements=[
                                            (
                                                "add_new_services",
                                                Checkbox(
                                                    label=_("Monitor undecided services"),
                                                    default_value=False,
                                                ),
                                            ),
                                            (
                                                "remove_vanished_services",
                                                Checkbox(
                                                    label=_("Remove vanished services"),
                                                    default_value=False,
                                                ),
                                            ),
                                            (
                                                "update_changed_service_labels",
                                                Checkbox(
                                                    label=_("Update service labels"),
                                                    default_value=False,
                                                ),
                                            ),
                                            (
                                                "update_changed_service_parameters",
                                                Checkbox(
                                                    label=_("Update service parameters"),
                                                    default_value=False,
                                                ),
                                            ),
                                            (
                                                "update_host_labels",
                                                Checkbox(
                                                    label=_("Update host labels"),
                                                    default_value=False,
                                                ),
                                            ),
                                        ],
                                        optional_keys=[],
                                        indent=False,
                                    ),
                                ),
                            ),
                        ],
                    ),
                ),
            ),
            (
                "keep_clustered_vanished_services",
                DropdownChoice(
                    title=_("Vanished clustered services"),
                    help=_(
                        "By default, we keep a record of vanished services "
                        "on the node if they are assigned to a cluster. When "
                        "a clustered service switches from one node to another, "
                        "it might not be seen on either node for one check "
                        "cycle. Keeping clustered services indefinitely keeps "
                        "us from losing them in this case. However, this means "
                        "that truly vanished clustered services will never be "
                        "removed from the cluster. If you choose to include "
                        "clustered service in the removal operation, vanished "
                        "services will be removed from clusters, at the risk "
                        "of losing services due to the described race condition."
                    ),
                    choices=[
                        (True, _("Always keep vanished clustered services")),
                        (False, _("Include vanished clustered services during removal")),
                    ],
                    default_value=True,
                ),
            ),
            (
                "group_time",
                Age(
                    title=_("Group discovery and activation for up to"),
                    help=_(
                        "A delay can be configured here so that multiple "
                        "discoveries can be activated in one go. This avoids frequent core "
                        "restarts in situations with frequent services changes."
                    ),
                    default_value=15 * 60,
                    # The cronjob (etc/cron.d/cmk_discovery) is executed every 5 minutes
                    minvalue=5 * 60,
                    display=["hours", "minutes"],
                ),
            ),
            (
                "excluded_time",
                ListOfTimeRanges(
                    title=_("Never do discovery or activate changes in the following time ranges"),
                    help=_(
                        "This avoids automatic changes during these times so "
                        "that the automatic system doesn't interfere with "
                        "user activity."
                    ),
                ),
            ),
            (
                "activation",
                DropdownChoice(
                    title=_("Automatic activation"),
                    choices=[
                        (True, _("Automatically activate changes")),
                        (False, _("Do not activate changes")),
                    ],
                    default_value=True,
                    help=_(
                        "Here, you can have the changes activated whenever services "
                        "have been added or removed."
                    ),
                ),
            ),
            (
                "service_filters",
                CascadingDropdown(
                    title=_("Service Filters"),
                    choices=[
                        (
                            "combined",
                            _("Combined white-/blacklist for new and vanished services"),
                            Dictionary(
                                elements=_get_periodic_discovery_dflt_service_filter_lists()
                            ),
                        ),
                        (
                            "dedicated",
                            _("Dedicated white-/blacklists for new and vanished services"),
                            Dictionary(
                                elements=_get_periodic_discovery_dflt_service_filter_lists()
                                + [
                                    (
                                        "vanished_service_whitelist",
                                        ListOfStrings(
                                            title=_("Remove only matching vanished services"),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "remove matching vanished services automatically. "
                                                "If you set both this and 'Don't remove matching vanished services', "
                                                "both rules have to apply for a service to be removed."
                                            ),
                                        ),
                                    ),
                                    (
                                        "vanished_service_blacklist",
                                        ListOfStrings(
                                            title=_("Don't remove matching vanished services"),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "prevent removing of matching vanished services automatically. "
                                                "If you set both this and 'Remove only matching vanished services', "
                                                "both rules have to apply for a service to be removed."
                                            ),
                                        ),
                                    ),
                                    (
                                        "changed_service_labels_whitelist",
                                        ListOfStrings(
                                            title=_("Change labels only for matching services"),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "change labels of services automatically. "
                                                "If you set both this and 'Don't change labels for matching services', "
                                                "both rules have to apply for a service's labels to be changed."
                                            ),
                                        ),
                                    ),
                                    (
                                        "changed_service_labels_blacklist",
                                        ListOfStrings(
                                            title=_("Don't change labels for matching services"),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "prevent changing of labels for services automatically. "
                                                "If you set both this and 'Change labels only for matching services', "
                                                "both rules have to apply for a service's labels to be changed."
                                            ),
                                        ),
                                    ),
                                    (
                                        "changed_service_params_whitelist",
                                        ListOfStrings(
                                            title=_("Change parameters only for matching services"),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "change parameters of services automatically. "
                                                "If you set both this and 'Don't change parameters for matching services', "
                                                "both rules have to apply for a service's parameters to be changed."
                                            ),
                                        ),
                                    ),
                                    (
                                        "changed_service_params_blacklist",
                                        ListOfStrings(
                                            title=_(
                                                "Don't change parameters for matching services"
                                            ),
                                            allow_empty=False,
                                            help=_(
                                                "Set service names or regular expression patterns here to "
                                                "prevent changing of parameters for services automatically. "
                                                "If you set both this and 'Change parameters only for matching services', "
                                                "both rules have to apply for a service's parameters to be changed."
                                            ),
                                        ),
                                    ),
                                ],
                            ),
                        ),
                    ],
                ),
            ),
        ],
        optional_keys=["service_filters", "keep_clustered_vanished_services"],
    )


def _migrate_custom_service_configuration_update(values: dict) -> dict:
    if "update_changed_service_parameters" not in values:
        values["update_changed_service_parameters"] = False
    return values


def _migrate_automatic_rediscover_parameters(
    param: int | tuple[str, dict[str, bool]],
) -> tuple[str, dict[str, bool]]:
    # already migrated to new format
    if isinstance(param, tuple):
        if param[0] == "update_everything" and param[1] is None:
            return param[0], {  # type: ignore[unreachable]
                "add_new_services": True,
                "remove_vanished_services": True,
                "update_changed_service_labels": True,
                "update_changed_service_parameters": True,
                "update_host_labels": True,
            }
        return param

    if param == 0:
        return (
            "custom",
            {
                "add_new_services": True,
                "remove_vanished_services": False,
                "update_changed_service_labels": False,
                "update_changed_service_parameters": False,
                "update_host_labels": True,
            },
        )

    if param == 1:
        return (
            "custom",
            {
                "add_new_services": False,
                "remove_vanished_services": True,
                "update_changed_service_labels": False,
                "update_changed_service_parameters": False,
                "update_host_labels": False,
            },
        )

    if param == 2:
        return (
            "custom",
            {
                "add_new_services": True,
                "remove_vanished_services": True,
                "update_changed_service_labels": False,
                "update_changed_service_parameters": False,
                "update_host_labels": True,
            },
        )

    if param == 3:
        return (
            "update_everything",
            {
                "add_new_services": True,
                "remove_vanished_services": True,
                "update_changed_service_labels": True,
                "update_changed_service_parameters": True,
                "update_host_labels": True,
            },
        )

    raise MKConfigError(f"Automatic rediscovery parameter {param} not implemented")


def _get_periodic_discovery_dflt_service_filter_lists() -> list[tuple[str, ValueSpec]]:
    return [
        (
            "service_whitelist",
            ListOfStrings(
                title=_("Activate only services matching"),
                allow_empty=False,
                help=_(
                    "Set service names or regular expression patterns here to "
                    "allow only matching services to be activated automatically. "
                    "If you set both this and 'Don't activate services matching', "
                    "both rules have to apply for a service to be activated."
                ),
            ),
        ),
        (
            "service_blacklist",
            ListOfStrings(
                title=_("Don't activate services matching"),
                allow_empty=False,
                help=_(
                    "Set service names or regular expression patterns here to "
                    "prevent matching services from being activated automatically. "
                    "If you set both this and 'Activate only services matching', "
                    "both rules have to apply for a service to be activated."
                ),
            ),
        ),
    ]


PeriodicDiscovery = HostRulespec(
    group=RulespecGroupMonitoringConfigurationInventoryAndCMK,
    name="periodic_discovery",
    valuespec=_valuespec_periodic_discovery,
)


def _valuespec_custom_service_attributes() -> ListOf:
    return ListOf(
        valuespec=CascadingDropdown(
            choices=_custom_service_attributes_custom_service_attribute_choices(),
            orientation="horizontal",
        ),
        title=_("Custom service attributes"),
        help=_('Use this rule set to assign <a href="%(url)s">%(label)s</a> to services.')
        % {
            "url": "global_settings.py?varname=custom_service_attributes",
            "label": _("Custom service attributes"),
        },
        allow_empty=False,
        validate=_custom_service_attributes_validate_unique_entries,
    )


CustomServiceAttributes = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="all",
    name="custom_service_attributes",
    valuespec=_valuespec_custom_service_attributes,
)


def _help_clustered_services() -> str:
    return _(
        "When you define HA clusters in Setup, then you also have to specify which services "
        "of a node should be assigned to the cluster and which services to the physical "
        "node. This is done by this rule set. Please note that the rule will be applied to "
        "the <i>nodes</i>, not to the cluster.<br><br>Please make sure that you reinventorize "
        "the cluster and the physical nodes after changing this rule set."
    )


ClusteredServices = BinaryServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    help_func=_help_clustered_services,
    item_type="service",
    name="clustered_services",
    title=lambda: _("Clustered services"),
)


def _valuespec_preferred_node(help_: str) -> tuple[str, ConfigHostname]:
    return ("primary_node", ConfigHostname(title=_("Preferred node"), help=help_))


def _valuespec_metrics_node() -> tuple[str, ConfigHostname]:
    return (
        "metrics_node",
        ConfigHostname(
            title=_("Override automatic metric selection"),
            label=_("Use metrics of"),
            help=_(
                "Since all nodes yield metrics with the same name, Checkmk has to decide which "
                "nodes' metrics to keep. By default, it will select the node that was crucial "
                "for the overall result (the preferred one if in doubt). "
                "You can override this automatism by specifying a node here."
            ),
        ),
    )


def _valuespec_clustered_services_config() -> CascadingDropdown:
    return CascadingDropdown(
        title=_("Aggregation options for clustered services"),
        help="%s <ul><li>%s</li></ul>"
        % (
            _("You can choose from different aggregation modes of clustered services:"),
            "</li><li>".join(
                (
                    _(
                        "Native: Use the cluster check function implemented by the check plug-in. "
                        "If it is available, it is probably the best choice, as it implements logic "
                        "specifically designed for the check plug-in in question. Implementing it is "
                        "optional however, so this might not be available (a warning will be displayed). "
                        "Consult the plug-ins manual page for details about its cluster behavior."
                    ),
                    _(
                        "Failover: The check function of the plug-in will be applied to each individual "
                        "node. The worst outcome will determine the overall state of the clustered "
                        "service. However only one node is supposed to send data, any additional nodes "
                        "results will least trigger a WARNING state."
                    ),
                    _(
                        "Worst: The check function of the plug-in will be applied to each individual node. "
                        "The worst outcome will determine the overall state of the clustered service."
                    ),
                    _(
                        "Best: The plug-in's check function will be applied to each individual node. "
                        "The best outcome will determine the overall state of the clustered service."
                    ),
                )
            ),
        ),
        choices=[
            ("native", _("Native cluster mode"), Dictionary(elements=[])),
            (
                "failover",
                _("Failover (only one node should be active)"),
                Dictionary(
                    elements=[
                        _valuespec_preferred_node(
                            _(
                                "If provided, the service result is expected to originate from the preferred "
                                "node. If the result originates from any other node, the service will at least "
                                "be in a WARNING state (even if the result itself is OK)."
                            )
                        ),
                        _valuespec_metrics_node(),
                    ]
                ),
            ),
            (
                "worst",
                _("Worst node wins"),
                Dictionary(
                    elements=[
                        _valuespec_preferred_node(
                            _(
                                "The results of the node in the worst state are displayed most prominently. "
                                "If multiple nodes share the same 'worst' state and a preferred "
                                "node is configured, the result of the preferred node will be chosen. "
                                "This is hopefully relevant most of the time: when all nodes are OK."
                            )
                        ),
                        _valuespec_metrics_node(),
                    ]
                ),
            ),
            (
                "best",
                _("Best node wins"),
                Dictionary(
                    elements=[
                        _valuespec_preferred_node(
                            _(
                                "The results of the node in the best state are displayed most prominently. "
                                "If multiple nodes share the same 'best' state and a preferred "
                                "node is configured, the result of the preferred node will be chosen. "
                                "This is hopefully relevant most of the time: when all nodes are OK."
                            )
                        ),
                        _valuespec_metrics_node(),
                    ]
                ),
            ),
        ],
        sorted=False,  # "leave them as they are", "yes, they are sorted the way I want" :-)
    )


ClusteredServicesConfiguration = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name="clustered_services_configuration",
    valuespec=_valuespec_clustered_services_config,
)


def _rename_host_in_clustered_services_configuration(
    old_name: HostName, new_name: HostName, rule: Rule
) -> bool:
    assert isinstance(rule.value, tuple)
    settings_ref = rule.value[1]
    if (primary_node := settings_ref.get("primary_node")) and primary_node == old_name:
        settings_ref["primary_node"] = new_name
        return True
    return False


def _valuespec_clustered_services_mapping() -> TextInput:
    return TextInput(
        title=_("Clustered services for overlapping clusters"),
        label=_("Assign services to the following cluster:"),
        help=_(
            'Clusters can share nodes, meaning they "overlap." '
            "In these scenarios, the standard rule set "
            "<i>Clustered services</i> is insufficient because it "
            "cannot determine which of the overlapping clusters a service on a shared "
            "node belongs to. Use this rule set to explicitly specify the cluster "
            "assignment for such services."
        ),
    )


ClusteredServicesMapping = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name="clustered_services_mapping",
    valuespec=_valuespec_clustered_services_mapping,
)


def _rename_host_in_clustered_services_mapping(
    old_name: HostName, new_name: HostName, rule: Rule
) -> bool:
    if rule.value == old_name:
        rule.value = new_name
        return True
    return False


def _valuespec_service_label_rules() -> Labels:
    return Labels(
        world=Labels.World.CONFIG,
        label_source=Labels.Source.RULESET,
        title=_("Service labels"),
        help=_("Use this rule set to assign labels to the service of your choice."),
    )


ServiceLabelRules = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="dict",
    name="service_label_rules",
    valuespec=_valuespec_service_label_rules,
)


def _valuespec_service_tag_rules() -> ListOf:
    return ListOf(
        valuespec=CascadingDropdown(
            choices=_service_tag_rules_tag_group_choices(),
            orientation="horizontal",
        ),
        title=_("Service tags"),
        help=_('Use this rule set to assign <a href="%(url)s">%(label)s</a> to services.')
        % {"url": "wato.py?mode=tags", "label": _("Tags")},
        allow_empty=False,
        validate=_service_tag_rules_validate_unique_entries,
    )


ServiceTagRules = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="all",
    name="service_tag_rules",
    valuespec=_valuespec_service_tag_rules,
)


def _valuespec_extra_host_conf_service_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Service period for hosts"),
        help=_(
            "When it comes to availability reporting, you might want the report "
            "to cover only certain time periods, e.g. only Monday to Friday "
            "from 8:00 to 17:00. You can do this by specifying a service period "
            "for hosts or services. In the reporting you can then decide to "
            "include, exclude or ignore such periods und thus e.g. create a report "
            "of the availability just within or without these times. <b>Note</b>: Changes in the "
            "actual <i>definition</i> of a time period will only be reflected in "
            "times <i>after</i> that change. Selecting a different service period "
            "will also be reflected in the past."
        ),
    )


ExtraHostConfServicePeriod = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name=RuleGroup.ExtraHostConf("service_period"),
    valuespec=_valuespec_extra_host_conf_service_period,
)


def _valuespec_host_label_rules() -> Labels:
    return Labels(
        world=Labels.World.CONFIG,
        label_source=Labels.Source.RULESET,
        title=_("Host labels"),
        help=_("Use this rule set to assign labels to hosts of your choice."),
    )


HostLabelRules = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    match_type="dict",
    name="host_label_rules",
    valuespec=_valuespec_host_label_rules,
)


def _valuespec_extra_service_conf_service_period() -> TimeperiodSelection:
    return TimeperiodSelection(
        title=_("Service period for services"),
        help=_(
            "When it comes to availability reporting, you might want the report "
            "to cover only certain time periods, e.g. only Monday to Friday "
            "from 8:00 to 17:00. You can do this by specifying a service period "
            "for hosts or services. In the reporting you can then decide to "
            "include, exclude or ignore such periods und thus e.g. create a report "
            "of the availability just within or without these times. <b>Note</b>: Changes in the "
            "actual <i>definition</i> of a time period will only be reflected in "
            "times <i>after</i> that change. Selecting a different service period "
            "will also be reflected in the past."
        ),
    )


def _valuespec_extra_host_conf_notes_url() -> TextInput:
    return TextInput(
        label=_("URL:"),
        title=_("Notes (URL) for hosts"),
        help=_(
            "With this setting you can set links to documentations for Hosts. "
            "You can use some macros within the URL which are dynamically "
            "replaced for each object. These are:<br>"
            "<ul>"
            "<li>$HOSTNAME$: Contains the name of the host</li>"
            "<li>$HOSTNAME_URL_ENCODED$: Same as above but URL encoded</li>"
            "<li>$HOSTADDRESS$: Contains the network address of the host</li>"
            "<li>$HOSTADDRESS_URL_ENCODED$: Same as above but URL encoded</li>"
            "<li>$USER_ID$: The user ID of the currently active user</li>"
            "</ul>"
        ),
        size=80,
    )


ExtraHostConfNotesUrl = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name=RuleGroup.ExtraHostConf("notes_url"),
    valuespec=_valuespec_extra_host_conf_notes_url,
)

ExtraServiceConfServicePeriod = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("service_period"),
    valuespec=_valuespec_extra_service_conf_service_period,
)


def _valuespec_extra_service_conf_display_name() -> TextInput:
    return TextInput(
        title=_("Alternative display name for Services"),
        help=_(
            "This rule set allows you to specify an alternative name "
            "to be displayed for certain services. This name is available as "
            "a column when creating new views or modifying existing ones. "
            "It is always visible in the details view of a service. In the "
            "availability reporting there is an option for using that name "
            "instead of the normal service name. It does <b>not</b> automatically "
            "replace the normal service name in all views.<br><br><b>Note</b>: The "
            "purpose of this rule set is to define unique names for several well-known "
            "services. It cannot rename services in general."
        ),
        size=64,
    )


ExtraServiceConfDisplayName = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("display_name"),
    valuespec=_valuespec_extra_service_conf_display_name,
)


def _valuespec_extra_service_conf_notes_url() -> TextInput:
    return TextInput(
        label=_("URL:"),
        title=_("Notes (URL) for services"),
        help=_(
            "With this setting you can set links to documentations for each service. "
            "You can use some macros within the URL which are dynamically "
            "replaced for each object. These are:<br>"
            "<ul>"
            "<li>$HOSTNAME$: Contains the name of the host</li>"
            "<li>$HOSTNAME_URL_ENCODED$: Same as above but URL encoded</li>"
            "<li>$HOSTADDRESS$: Contains the network address of the host</li>"
            "<li>$HOSTADDRESS_URL_ENCODED$: Same as above but URL encoded</li>"
            "<li>$SERVICEDESC$: Contains the service name "
            "(in case this is a service)</li>"
            "<li>$SERVICEDESC_URL_ENCODED$: Same as above but URL encoded</li>"
            "<li>$USER_ID$: The user ID of the currently active user</li>"
            "</ul>"
        ),
        size=80,
    )


ExtraServiceConfNotesUrl = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("notes_url"),
    valuespec=_valuespec_extra_service_conf_notes_url,
)


def _valuespec_automatic_host_removal(edition: Edition) -> CascadingDropdown:
    return CascadingDropdown(
        title=_("Automatic host removal"),
        help=_("Configure the automatic removal of monitored hosts.")
        + (
            (
                _(
                    " <b>Note</b>: To restrict this rule to hosts created via "
                    '<a href="%(url)s">auto-registration</a>, use the host label '
                    "<tt>cmk/agent_auto_registered:yes</tt>."
                )
                % {
                    "url": makeuri_contextless(
                        request,
                        [("mode", "agent_registration")],
                        filename="wato.py",
                    )
                }
            )
            if edition in (Edition.ULTIMATEMT, Edition.ULTIMATE)
            else ""
        ),
        sorted=False,
        choices=[
            (
                "enabled",
                _("Enable automatic host removal"),
                Dictionary(
                    elements=[
                        (
                            "checkmk_service_crit",
                            Age(
                                title=_("Duration of CRITICAL state of 'Check_MK' service"),
                                help=_(
                                    "Automatically remove hosts whose 'Check_MK' service has been in the state "
                                    "CRITICAL for longer than the configured time period."
                                ),
                                display=("days", "hours", "minutes"),
                            ),
                        ),
                    ],
                    optional_keys=False,
                ),
            ),
            (
                "disabled",
                _("Disable automatic host removal"),
                FixedValue(
                    value=None,
                    totext="",
                ),
            ),
        ],
    )


def AutomaticHostRemoval(edition: Edition) -> HostRulespec:
    return HostRulespec(
        group=RulespecGroupHostsMonitoringRulesVarious,
        name="automatic_host_removal",
        valuespec=lambda: _valuespec_automatic_host_removal(edition),
    )


# .
#   .--User interface------------------------------------------------------.
#   |   _   _                 ___       _             __                   |
#   |  | | | |___  ___ _ __  |_ _|_ __ | |_ ___ _ __ / _| __ _  ___ ___    |
#   |  | | | / __|/ _ \ '__|  | || '_ \| __/ _ \ '__| |_ / _` |/ __/ _ \   |
#   |  | |_| \__ \  __/ |     | || | | | ||  __/ |  |  _| (_| | (_|  __/   |
#   |   \___/|___/\___|_|    |___|_| |_|\__\___|_|  |_|  \__,_|\___\___|   |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | User interface specific rule sets                                    |
#   '----------------------------------------------------------------------'


def _valuespec_extra_host_conf_icon_image() -> IconSelector:
    return IconSelector(
        title=_("Icon image for hosts in status GUI"),
        help=_(
            "You can assign icons to hosts for the status GUI. Put your images into <tt>%(path)s</tt>. "
        )
        % {"path": str(cmk.utils.paths.omd_root / "local/share/check_mk/web/htdocs/images/icons")},
        with_emblem=False,
    )


ExtraHostConfIconImage = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name=RuleGroup.ExtraHostConf("icon_image"),
    valuespec=_valuespec_extra_host_conf_icon_image,
)


def _valuespec_extra_service_conf_icon_image() -> IconSelector:
    return IconSelector(
        title=_("Icon image for services in status GUI"),
        help=_(
            "You can assign icons to services for the status GUI. "
            "Put your images into <tt>%(path)s</tt>. "
        )
        % {"path": str(cmk.utils.paths.omd_root / "local/share/check_mk/web/htdocs/images/icons")},
        with_emblem=False,
        default_value=None,
    )


ExtraServiceConfIconImage = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("icon_image"),
    valuespec=_valuespec_extra_service_conf_icon_image,
)


def UserIconOrAction(title: str, help: str) -> DropdownChoice:  # noqa: A002
    empty_text = _(
        "In order to be able to choose actions here, you need to "
        '<a href="%(url)s">define your own actions</a>.'
    ) % {"url": "global_settings.py?varname=user_icons_and_actions"}

    return DropdownChoice(
        title=title,
        choices=_list_user_icons_and_actions,
        empty_text=empty_text,
        help=help + " " + empty_text,
    )


def _list_user_icons_and_actions() -> DropdownChoiceEntries:
    choices = []
    for key, action in active_config.user_icons_and_actions.items():
        label = key
        if "title" in action:
            label += " - " + action["title"]
        if "url" in action:
            label += " (" + action["url"][0] + ")"

        choices.append((key, label))
    return sorted(choices, key=lambda x: x[1])


def _valuespec_host_icons_and_actions() -> DropdownChoice:
    return UserIconOrAction(
        title=_("Custom icons or actions for hosts in status GUI"),
        help=_("You can assign icons or actions to hosts for the status GUI."),
    )


HostIconsAndActions = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    match_type="all",
    name="host_icons_and_actions",
    valuespec=_valuespec_host_icons_and_actions,
)


def _valuespec_service_icons_and_actions() -> DropdownChoice:
    return UserIconOrAction(
        title=_("Custom icons or actions for services in status GUI"),
        help=_("You can assign icons or actions to services for the status GUI."),
    )


ServiceIconsAndActions = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    match_type="all",
    name="service_icons_and_actions",
    valuespec=_valuespec_service_icons_and_actions,
)


def _valuespec_extra_host_conf__ESCAPE_PLUGIN_OUTPUT() -> DropdownChoice:
    return DropdownChoice(
        title=_("Escape HTML in host output (dangerous to deactivate - read help)"),
        help=_(
            "By default, for security reasons, the GUI does not interpret any HTML "
            "code received from external sources, like plug-in output or log messages. "
            "If you are really sure what you are doing and need to have HTML code, like "
            "links rendered, disable this option. Be aware, you might open the way "
            "for several injection attacks."
        )
        + _(
            "The configured value for a host is accessible in notifications as well via the "
            "variable <tt>HOST_ESCAPE_PLUGIN_OUTPUT</tt> of the notification context."
        ),
        choices=[
            ("1", _("Escape HTML")),
            ("0", _("Don't escape HTML (dangerous - please read context help)")),
        ],
        default_value="1",
    )


ExtraHostConfEscapePluginOutput = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name=RuleGroup.ExtraHostConf("_ESCAPE_PLUGIN_OUTPUT"),
    valuespec=_valuespec_extra_host_conf__ESCAPE_PLUGIN_OUTPUT,
)


def _valuespec_extra_service_conf__ESCAPE_PLUGIN_OUTPUT() -> DropdownChoice:
    return DropdownChoice(
        title=_("Escape HTML in service output (dangerous to deactivate - read help)"),
        help=_(
            "By default, for security reasons, the GUI does not interpret any HTML "
            "code received from external sources, like service output or log messages. "
            "If you are really sure what you are doing and need to have HTML code, like "
            "links rendered, disable this option. Be aware, you might open the way "
            "for several injection attacks. "
        )
        + _(
            "The configured value for a service is accessible in notifications as well via the "
            "variable <tt>SERVICE_ESCAPE_PLUGIN_OUTPUT</tt> of the notification context."
        ),
        choices=[
            ("1", _("Escape HTML")),
            ("0", _("Don't escape HTML (dangerous - please read context help)")),
        ],
        default_value="1",
    )


ExtraServiceConfEscapePluginOutput = ServiceRulespec(
    group=RulespecGroupMonitoringConfigurationVarious,
    item_type="service",
    name=RuleGroup.ExtraServiceConf("_ESCAPE_PLUGIN_OUTPUT"),
    valuespec=_valuespec_extra_service_conf__ESCAPE_PLUGIN_OUTPUT,
)


class RulespecGroupAgentGeneralSettings(RulespecSubGroup):
    @property
    @override
    def main_group(self) -> type[RulespecGroup]:
        return RulespecGroupAgent

    @property
    @override
    def sub_group_name(self) -> str:
        return "general_settings"

    @property
    @override
    def title(self) -> str:
        return _("General settings")


def _help_dyndns_hosts() -> str:
    return _(
        "This rule set selects hosts for dynamic DNS lookup during monitoring. Normally the "
        "IP addresses of hosts are statically configured or looked up when you activate "
        "the changes. In some rare cases DNS lookups must be done each time a host is "
        "connected, e.g., when the IP address of the host is dynamic and can change."
    )


DyndnsHosts = BinaryHostRulespec(
    group=RulespecGroupAgentGeneralSettings,
    help_func=_help_dyndns_hosts,
    name="dyndns_hosts",
    title=lambda: _("Hosts with dynamic DNS lookup"),
)


def _valuespec_primary_address_family() -> DropdownChoice:
    return DropdownChoice(
        choices=[
            ("ipv4", _("IPv4")),
            ("ipv6", _("IPv6")),
        ],
        title=_("Primary IP address family of dual-stack hosts"),
        help=_(
            "When you configure dual-stack host (IPv4 + IPv6) monitoring in Checkmk, "
            "normally IPv4 is used as the primary address family to communicate with this "
            "host. The other family, IPv6, is just being pinged. You can use this rule "
            "to invert this behavior to use IPv6 as the primary address family."
        ),
    )


PrimaryAddressFamily = HostRulespec(
    group=RulespecGroupAgentGeneralSettings,
    name="primary_address_family",
    valuespec=_valuespec_primary_address_family,
)


def _valuespec_snmp_communities() -> Alternative:
    return SNMPCredentials(
        title=_("SNMP credentials of monitored hosts"),
        help=_(
            'By default, Checkmk uses the community "public" to contact '
            "hosts via SNMPv1/v2. This rule can be used to customize the "
            "credentials to be used when contacting hosts via SNMP."
        ),
    )


SnmpCommunities = HostRulespec(
    group=RulespecGroupAgentSNMP,
    name="snmp_communities",
    valuespec=_valuespec_snmp_communities,
)


def _valuespec_management_board_config() -> CascadingDropdown:
    return CascadingDropdown(
        title=_("Management board config"),
        choices=[
            ("snmp", _("SNMP"), SNMPCredentials()),
            ("ipmi", _("IPMI"), IPMIParameters()),
        ],
    )


ManagementBoardConfig = HostRulespec(
    group=RulespecGroupAgentSNMP,
    name="management_board_config",
    valuespec=_valuespec_management_board_config,
    is_deprecated=True,
)


def _valuespec_snmp_character_encodings() -> DropdownChoice:
    return DropdownChoice(
        title=_("Output text encoding settings for SNMP devices"),
        help=_(
            "Some devices send texts in non-ASCII characters. Checkmk "
            "always assumes UTF-8 encoding. You can declare other "
            "encodings here"
        ),
        choices=[
            ("utf-8", _("UTF-8")),
            ("latin1", _("latin1")),
            ("cp437", _("cp437")),
        ],
    )


SnmpCharacterEncodings = HostRulespec(
    group=RulespecGroupAgentSNMP,
    name="snmp_character_encodings",
    valuespec=_valuespec_snmp_character_encodings,
)


def _help_enable_snmpv2c() -> str:
    return _(
        "Use this rule to enable the use of SNMP version 2c instead of the default SNMP version 1."
        " Checkmk defaults to SNMPv1 in order to support as many devices as possible."
        " In practice, most SNMP devices also support SNMPv2c, which has two advantages:"
        ' It supports 64-bit counters and the "bulk walk" query, which is faster and saves CPU and network resources.'
        " Use this rule to configure SNMPv2c for as many devices as possible."
        ' However, please be aware that some buggy devices might not properly support "bulk walk" queries.'
        ' For those, you may want to try disabling them using the rule set "%(ruleset)s".'
    ) % {"ruleset": _("Disable bulk walks")}


BulkwalkHosts = BinaryHostRulespec(
    group=RulespecGroupAgentSNMP,
    help_func=_help_enable_snmpv2c,
    name="bulkwalk_hosts",
    title=lambda: _("Enable SNMPv2c for hosts"),
)

ManagementBulkwalkHosts = BinaryHostRulespec(
    group=RulespecGroupAgentSNMP,
    help_func=_help_enable_snmpv2c,
    name="management_bulkwalk_hosts",
    title=lambda: _("Enable SNMPv2c for management boards"),
    is_deprecated=True,
)


def _valuespec_snmp_bulk_size() -> Integer:
    return Integer(
        title=_("Bulk walk: number of OIDs per bulk"),
        label=_("Number of OIDs to request per bulk: "),
        minvalue=1,
        maxvalue=100,
        default_value=10,
        help=_(
            "This variable allows you to configure the number of OIDs Checkmk should request "
            "at once. This rule only applies to SNMP hosts that are configured to be bulk "
            "walk hosts. You may want to use this rule to tune SNMP performance. Be aware: A "
            "higher value is not always better. It may decrease the transactions between "
            "Checkmk and the target system, but may increase the OID overhead in case you "
            "only need a small amount of OIDs."
        ),
    )


SnmpBulkSize = HostRulespec(
    group=RulespecGroupAgentSNMP,
    name="snmp_bulk_size",
    valuespec=_valuespec_snmp_bulk_size,
)


def _help_snmp_without_sys_descr() -> str:
    return _(
        "Devices which do not publish the system description OID .1.3.6.1.2.1.1.1.0 are "
        "normally ignored by the SNMP inventory. Use this rule set to select hosts which "
        "should nevertheless be checked."
    )


SnmpWithoutSysDescr = BinaryHostRulespec(
    group=RulespecGroupAgentSNMP,
    help_func=_help_snmp_without_sys_descr,
    name="snmp_without_sys_descr",
    title=lambda: _("Hosts without system description OID"),
)


def _help_snmpv2c_without_bulkwalk() -> str:
    return _(
        'Some SNMPv2c/v3 capable devices do not properly support "bulk walk" queries.'
        ' For those you can disable "bulk walk" queries with this rule set.'
        " Please be aware that you should only do this if no other approach is feasible"
        " (e.g. limiting the bulk size), as bulk walks are much more performant."
    )


Snmpv2CHosts = BinaryHostRulespec(
    group=RulespecGroupAgentSNMP,
    help_func=_help_snmpv2c_without_bulkwalk,
    name="snmpv2c_hosts",
    title=lambda: _("Disable bulk walks"),
)


def _valuespec_snmp_timing() -> Dictionary:
    return Dictionary(
        title=_("Timing settings for SNMP access"),
        help=_(
            "This rule decides about the number of retries and timeout values "
            "for the SNMP access to devices."
        ),
        elements=[
            (
                "timeout",
                Float(
                    title=_("Response timeout for a single query"),
                    help=_(
                        "After a request is sent to the remote SNMP agent, the service will wait "
                        "up to the provided timeout limit before assuming that the answer got "
                        "lost. It will then retry to obtain an answer by sending another "
                        "request.\n"
                        "In the worst case, the total duration of the service can take up to the "
                        "product of the number of retries and the timeout duration. In "
                        "consequence, you should provide combined reasonable values for both "
                        "parameters."
                    ),
                    default_value=1,
                    minvalue=0.1,
                    maxvalue=60,
                    allow_int=True,
                    unit=_("sec"),
                    size=6,
                ),
            ),
            (
                "retries",
                Integer(
                    title=_("Number of retries"),
                    default_value=5,
                    minvalue=0,
                    maxvalue=50,
                ),
            ),
        ],
    )


SnmpTiming = HostRulespec(
    factory_default={"retries": 5, "timeout": 1},
    group=RulespecGroupAgentSNMP,
    match_type="dict",
    name="snmp_timing",
    valuespec=_valuespec_snmp_timing,
)


def _help_snmp_backend() -> str:
    return _(
        "The backend used for all SNMP hosts is configured with the global "
        "setting 'Choose SNMP backend'. Some SNMP devices have problems with "
        "one or the other SNMP implementation, so you can use this rule to "
        "select the backend for these hosts. The classic backend calls the "
        "Net-SNMP command line tools, starting a new program for every "
        "request. The inline backend, which is shipped in the commercial "
        "editions, calls the respective libraries directly via their Python "
        "bindings and reduces the load on the monitoring host significantly. "
        "Only the backends this installation provides are offered here."
    )


def _transform_snmp_backend_hosts_to_valuespec(backend: object) -> SNMPBackendEnum:
    match backend:
        case "inline":
            return SNMPBackendEnum.INLINE
        case "classic":
            return SNMPBackendEnum.CLASSIC
        case other:
            raise MKConfigError(f"SNMPBackendEnum {other!r} not implemented")


def _valuespec_snmp_backend(edition: Edition) -> Transform:
    classic = (SNMPBackendEnum.CLASSIC, _("Use classic backend"))
    inline = (SNMPBackendEnum.INLINE, _("Use inline SNMP backend"))
    return Transform(
        valuespec=DropdownChoice(
            title=_("Choose SNMP backend"),
            choices=[classic] if edition is Edition.COMMUNITY else [inline, classic],
        ),
        to_valuespec=_transform_snmp_backend_hosts_to_valuespec,
        from_valuespec=_transform_snmp_backend_from_valuespec,
    )


def make_snmp_backend_hosts_rulespec(edition: Edition) -> HostRulespec:
    return HostRulespec(
        valuespec=lambda: _valuespec_snmp_backend(edition),
        group=RulespecGroupAgentSNMP,
        help_func=_help_snmp_backend,
        name="snmp_backend_hosts",
        title=lambda: _("Hosts using a specific SNMP backend"),
    )


def _help_usewalk_hosts() -> str:
    return _(
        "This rule set helps in test and development. You can create stored SNMP walks on "
        "the command line with cmk --snmpwalk HOSTNAME. A host that is configured with "
        "this rule set will then use the information from that file instead of using real "
        "SNMP."
    )


UsewalkHosts = BinaryHostRulespec(
    group=RulespecGroupAgentSNMP,
    help_func=_help_usewalk_hosts,
    name="usewalk_hosts",
    title=lambda: _("Simulating SNMP by using a stored SNMP walk"),
)


def _valuespec_snmp_ports() -> Integer:
    return NetworkPort(
        minvalue=1,
        maxvalue=65535,
        default_value=161,
        title=_("UDP port used for SNMP"),
        help=_(
            "This variable allows you to customize the UDP port to be used to "
            "communicate via SNMP on a per-host-basis."
        ),
    )


SnmpPorts = HostRulespec(
    group=RulespecGroupAgentSNMP,
    name="snmp_ports",
    valuespec=_valuespec_snmp_ports,
)


class RulespecGroupAgentCMKAgent(RulespecSubGroup):
    @property
    @override
    def main_group(self) -> type[RulespecGroup]:
        return RulespecGroupAgent

    @property
    @override
    def sub_group_name(self) -> str:
        return "check_mk_agent"

    @property
    @override
    def title(self) -> str:
        return _("Checkmk agent")


def _valuespec_agent_ports() -> Integer:
    return NetworkPort(
        minvalue=1,
        maxvalue=65535,
        default_value=6556,
        help=_(
            "This variable allows to specify the TCP port to "
            "be used to connect to the agent on a per-host-basis. "
        ),
    )


def _valuespec_agent_ports_migrated() -> Migrate[dict[str, Any]]:
    # All keys are mandatory: merging the matching rules then yields the first matching rule.
    return Migrate(
        valuespec=Dictionary(
            title=_("TCP port for connection to Checkmk agent"),
            optional_keys=False,
            elements=[("port", _valuespec_agent_ports())],
        ),
        migrate=_migrate_agent_ports,
    )


def _migrate_agent_ports(value: object) -> dict[str, object]:
    match value:
        case dict():
            return value
        case int():
            return {"port": value}
        case _:
            raise ValueError(f"Unexpected value: {value!r}")


AgentPorts = HostRulespec(
    group=RulespecGroupAgentCMKAgent,
    match_type="dict",
    name="agent_ports",
    valuespec=_valuespec_agent_ports_migrated,
)


def _valuespec_tcp_connect_timeouts() -> Float:
    return Float(
        minvalue=1.0,
        default_value=5.0,
        unit="sec",
        title=_("Agent TCP connect timeout"),
        help=_(
            "Timeout for TCP connect to the Checkmk agent in seconds. If the connection "
            "to the agent cannot be established within this time, it is considered to be unreachable. "
            "Note: This does <b>not</b> limit the time the agent needs to "
            "generate its output. "
            "This rule can be used to specify a timeout on a per-host-basis."
        ),
    )


TcpConnectTimeouts = HostRulespec(
    group=RulespecGroupAgentCMKAgent,
    name="tcp_connect_timeouts",
    valuespec=_valuespec_tcp_connect_timeouts,
)


def _valuespec_encryption_handling() -> Dictionary:
    return Dictionary(
        title=_("Enforce agent data encryption"),
        elements=[
            (
                "accept",
                DropdownChoice(
                    title=_("Server-side handling of unencrypted data"),
                    help=_(
                        "The agent can send data either using TLS encryption, a symmetric encryption, or unencrypted."
                        " This rule determines how the monitoring site handles each type of data, in case it is sent by the agent."
                        " Data encrypted using TLS is always accepted."
                        " Note: This does not prevent the unencrypted data being sent over the network in all cases."
                    ),
                    default_value="any_and_plain",
                    choices=[
                        ("tls_encrypted_only", _("Accept TLS encrypted connections only")),
                        ("any_encrypted", _("Accept all types of encryption")),
                        (
                            "any_and_plain",
                            _("Accept all incoming data, including unencrypted"),
                        ),
                    ],
                ),
            ),
        ],
        optional_keys=[],
    )


EncryptionHandling = HostRulespec(
    group=RulespecGroupHostsMonitoringRulesVarious,
    name="encryption_handling",
    valuespec=_valuespec_encryption_handling,
)


def _valuespec_agent_encryption() -> Alternative:
    return Alternative(
        title=_("Symmetric encryption (Linux, Solaris, Windows)"),
        elements=[
            FixedValue(
                title="Do not apply symmetric encryption",
                value=None,
                totext="",
            ),
            PasswordSpec(
                title="Configure shared secret and apply symmetric encryption",
                pwlen=16,
                allow_empty=False,
            ),
        ],
    )


def _valuespec_agent_encryption_migrated() -> Migrate[dict[str, Any]]:
    # All keys are mandatory: merging the matching rules then yields the first matching rule.
    return Migrate(
        valuespec=Dictionary(
            title=_("Symmetric encryption (Linux, Solaris, Windows)"),
            help=_(
                "If you cannot use the Agent Controllers encrypted TLS connections,"
                " you can resort to the old OpenSSH based symmetric encryption (if your host system supports it)."
                " Note that using this encryption in addition to the TLS encryption is not only useless,"
                " but also prevents the controller from compressing the data for transport."
            ),
            optional_keys=False,
            elements=[("passphrase", _valuespec_agent_encryption())],
        ),
        migrate=_migrate_agent_encryption,
    )


def _migrate_agent_encryption(value: object) -> dict[str, object]:
    match value:
        case dict():
            return value
        case str() | None:
            return {"passphrase": value}
        case False:
            # Agents baked before stored False as the default.
            return {"passphrase": None}
        case _:
            raise ValueError(f"Unexpected value: {value!r}")


AgentEncryption = HostRulespec(
    group=RulespecGroupAgentCMKAgent,
    match_type="dict",
    name="agent_encryption",
    valuespec=_valuespec_agent_encryption_migrated,
)


def _common_check_mk_exit_status_elements() -> list[tuple[str, DropdownChoice[int]]]:
    return [
        (
            "warnings",
            MonitoringState(
                default_value=1,
                title=_("State in case the data source reports warnings"),
                help=_(
                    "Data sources can report problems that did not stop them from "
                    "producing data, for example a single endpoint the configured "
                    "account is not allowed to access. Warnings result in the state "
                    "configured here. Informational messages are always OK."
                ),
            ),
        ),
        (
            "connection",
            MonitoringState(default_value=2, title=_("State in case of connection problems")),
        ),
        (
            "timeout",
            MonitoringState(default_value=2, title=_("State in case of a timeout")),
        ),
        (
            "exception",
            MonitoringState(default_value=3, title=_("State in case of unhandled exception")),
        ),
    ]


def _factory_default_check_mk_exit_status() -> dict[str, dict[str, int]]:
    return {
        "overall": {
            "warnings": 1,
            "connection": 2,
            "timeout": 2,
            "exception": 3,
            "missing_sections": 1,
        },
    }


# The keys became mandatory in 3.0.0, fill in the former defaults.
def _migrate_individual(params: Mapping[str, object]) -> dict[str, object]:
    return {"warnings": 1, "connection": 2, "timeout": 2, "exception": 3, **params}


def _migrate_overall(params: Mapping[str, object]) -> dict[str, object]:
    return {"missing_sections": 1, **_migrate_individual(params)}


def _individual_spec(title: str) -> Migrate:
    return Migrate(
        migrate=_migrate_individual,
        valuespec=Dictionary(
            title=title,
            elements=_common_check_mk_exit_status_elements(),
            required_keys=["warnings", "connection", "timeout", "exception"],
        ),
    )


def _valuespec_check_mk_exit_status() -> Dictionary:
    return Dictionary(
        title=_("Status of the Checkmk services"),
        help=_(
            "This rule set specifies the total status of the 'Check_MK' services <i>Check_MK</i>, "
            "<i>Check_MK Discovery</i> and <i>Check_MK HW/SW inventory</i> in case of various "
            "error situations. One use case is the monitoring of hosts that are not always up. "
            "You can have Checkmk in an OK status here if the host is not reachable. Note: the "
            "<i>Timeout</i> setting only works when using the Checkmk Micro Core. "
            "While the state is not OK, the automatic service discovery skips the host, as the "
            "data is probably incomplete. If you set a state to OK, the discovery only uses the "
            "data of the remaining data sources, so the services of the failing data source may "
            "be considered vanished. A special agent that exits with an error is treated as a "
            "connection problem."
        ),
        elements=[
            (
                "overall",
                Migrate(
                    Dictionary(
                        title=_("Overall status"),
                        elements=_common_check_mk_exit_status_elements()
                        + [
                            (
                                "missing_sections",
                                MonitoringState(
                                    default_value=1,
                                    title=_("State if check plug-ins received no monitoring data"),
                                ),
                            ),
                            (
                                "specific_missing_sections",
                                ListOf(
                                    valuespec=Tuple(
                                        elements=[
                                            RegExp(
                                                help=_(
                                                    'In addition to setting the generic "Missing monitoring '
                                                    'data" state above you can specify a regex pattern to '
                                                    "match specific check plug-ins and give them an individual "
                                                    "state in case they receive no monitoring data. Note that "
                                                    "the first match is used."
                                                ),
                                                mode=RegExp.prefix,
                                            ),
                                            MonitoringState(),
                                        ],
                                        orientation="horizontal",
                                    ),
                                    title=_(
                                        "State if specific check plug-ins receive no monitoring data."
                                    ),
                                ),
                            ),
                        ],
                        required_keys=[
                            "warnings",
                            "connection",
                            "timeout",
                            "exception",
                            "missing_sections",
                        ],
                    ),
                    migrate=_migrate_overall,
                ),
            ),
            (
                "individual",
                Dictionary(
                    title=_("Individual states per data source"),
                    elements=[
                        (
                            "agent",
                            _individual_spec(_("Agent")),
                        ),
                        (
                            "programs",
                            _individual_spec(_("Programs")),
                        ),
                        (
                            "special",
                            _individual_spec(_("Special agent")),
                        ),
                        (
                            "snmp",
                            _individual_spec(_("SNMP")),
                        ),
                        (
                            "mgmt_snmp",
                            _individual_spec(_("SNMP Management Board")),
                        ),
                        (
                            "mgmt_ipmi",
                            _individual_spec(_("IPMI management board")),
                        ),
                        (
                            "piggyback",
                            _individual_spec(_("Piggyback")),
                        ),
                        (
                            "otel_metrics",
                            # weblate-flags: read-only, domain-specific
                            _individual_spec(_("Telemetry metrics")),
                        ),
                    ],
                ),
            ),
        ],
    )


CheckMkExitStatus = HostRulespec(
    factory_default=_factory_default_check_mk_exit_status(),
    group=RulespecGroupAgentCMKAgent,
    match_type="dict",
    name="check_mk_exit_status",
    valuespec=_valuespec_check_mk_exit_status,
)


def _valuespec_check_mk_agent_target_versions() -> CascadingDropdown:
    return CascadingDropdown(
        title=_("Check for correct version of Checkmk agent"),
        help=_('This rule set is deprecated. Please use the rule set <i>"%(ruleset)s"</i> instead.')
        % {"ruleset": _("Checkmk agent installation auditing")},
        choices=[
            ("ignore", _("Ignore the version")),
            ("site", _("Same version as the monitoring site")),
            (
                "specific",
                _("Specific version"),
                TextInput(
                    allow_empty=False,
                ),
            ),
            (
                "at_least",
                _("At least"),
                Dictionary(
                    elements=[
                        (
                            "release",
                            TextInput(
                                title=_("Official Release version"),
                                allow_empty=False,
                            ),
                        ),
                        (
                            "daily_build",
                            TextInput(
                                title=_("Daily build"),
                                allow_empty=False,
                            ),
                        ),
                    ]
                ),
            ),
        ],
        default_value="ignore",
    )


CheckMkAgentTargetVersions = HostRulespec(
    group=RulespecGroupAgentCMKAgent,
    name="check_mk_agent_target_versions",
    valuespec=_valuespec_check_mk_agent_target_versions,
    is_deprecated=True,
)


def _valuespec_agent_config_only_from_migrated() -> Migrate[dict[str, Any]]:
    # All keys are mandatory: merging the matching rules then yields the first matching rule.
    return Migrate(
        valuespec=Dictionary(
            title=_("Allowed agent access via IP address (Linux, Windows)"),
            optional_keys=False,
            elements=[
                ("allowed_addresses", ListOfStrings(valuespec=IPNetwork())),
            ],
            help=_(
                "This rule allows you to restrict the access to the "
                "Checkmk agent to certain IP addresses and networks. "
                "Usually you configure just the IP addresses of your "
                "Checkmk servers here. You can enter either IP addresses "
                "in the form <tt>1.2.3.4</tt> or networks in the style "
                "<tt>1.2.0.0/16</tt>. If you leave this configuration empty "
                "or create no rule then <b>all</b> addresses are allowed to "
                "access the agent. IPv6 addresses and networks are also allowed."
            )
            + _(
                "If you are using the Agent Bakery, the configuration will be "
                "used for restricting network access to the baked agents. On Linux, a systemd "
                "installation >= systemd 235 or an xinetd installation is needed. Please note "
                "that the agent will be inaccessible if a Linux host doesn't meet these prerequisites, "
                "i.e. an activation of a service that can't realize the IP restriction will be "
                'prevented on agent package installation, see "Checkmk agent network service (Linux)" '
                "rule set. Even if you don't use the Bakery, the configured IP address "
                "restrictions of a host will be verified against the allowed "
                "IP addresses reported by the agent. This is done during "
                "monitoring by the 'Check_MK' service."
            ),
        ),
        migrate=_migrate_only_from,
    )


def _migrate_only_from(value: object) -> dict[str, object]:
    match value:
        case dict():
            return value
        case list():
            return {"allowed_addresses": value}
        case _:
            raise ValueError(f"Unexpected value: {value!r}")


AgentConfigOnlyFrom = HostRulespec(
    group=RulespecGroupMonitoringAgentsGenericOptions,
    match_type="dict",
    name=RuleGroup.AgentConfig("only_from"),
    valuespec=_valuespec_agent_config_only_from_migrated,
)


def _valuespec_piggyback_translation() -> Dictionary:
    return HostnameTranslation(
        title=_("Host name translation for piggybacked hosts"),
        help_txt=_(
            "Some agents or agent plug-ins send data not only for the queried host but also "
            'for other hosts "piggyback" with their own data. This is the case '
            "for the vSphere special agent and the SAP R/3 plug-in, for example. The host names "
            "that these agents send must match the host names in your monitoring configuration. "
            "If that is not the case, you can define a host name translation with this rule. "
            'Note: This rule must be configured for the "pig" - i.e., the host the '
            "agent is running on. It is not applied to the translated piggybacked hosts."
            "<br><br>"
            "The 'Multiple regular expressions' and 'Explicit name mapping' options match against "
            "the raw host names as sent by the agent. Keep in mind that Checkmk only allows "
            "letters, digits, dashes, underscores, and dots in host names, so any other characters "
            "are automatically converted into underscores when the piggybacked host is created in "
            "monitoring. This means that if, for example, an agent sends the host name "
            "'My virtual machine', Checkmk stores it as 'My_virtual_machine'. Your translation "
            "rules should therefore be written to match the original name as sent by the agent, not"
            " the converted underscore variant."
        ),
    )


PiggybackTranslation = HostRulespec(
    group=RulespecGroupAgentGeneralSettings,
    match_type="dict",
    name="piggyback_translation",
    valuespec=_valuespec_piggyback_translation,
)


def _valuespec_service_description_translation() -> Dictionary:
    return ServiceDescriptionTranslation(
        title=_("Translation of service names"),
        help_txt=_(
            "Within this rule set service names can be translated similar to the rule set "
            "<tt>Host name translation for piggybacked hosts</tt>. Services such as "
            "<tt>Check_MK</tt>, <tt>Check_MK Agent</tt>, <tt>Check_MK Discovery</tt>, "
            "<tt>Check_MK inventory</tt>, and <tt>Check_MK HW/SW inventory</tt> are excluded. "
            "<b>Attention:</b><ul>"
            "<li>Downtimes and other configured rules which match these "
            "services have to be adapted.</li>"
            "<li>Metrics and graphs will begin from scratch for translated services.</li>"
            "<li>Especially configured check parameters keep their functionality further on.</li>"
            "<li>This new rule set translates also the item part of a service name. "
            "This means that after such a translation, the item may be gone, but is used in the "
            "conditions of the parameters further on, if any parameters are configured. "
            "This might be confusing.</li></ul>"
            "This rule should only be configured in the early stages."
        ),
    )


ServiceDescriptionTranslationRulespec = HostRulespec(
    group=RulespecGroupAgentGeneralSettings,
    name="service_description_translation",
    valuespec=_valuespec_service_description_translation,
    # A NOTE on the match type:
    # I'm adding "first" here now, because it makes the default explicit.
    # However: the match type seems to be "first" for "case", and "accumulated" for "mapping" and "regex".
    # We are accumulating in a way that forgets the order of the rules :-(
    match_type="first",
)


def get_snmp_section_names() -> list[tuple[str, str]]:
    sections = get_section_information_cached(debug=active_config.debug)
    section_choices = {(s["name"], s["name"]) for s in sections.values() if s["type"] == "snmp"}
    return sorted(section_choices)


def _valuespec_snmp_fetch_interval() -> Tuple:
    return Tuple(
        title=_("Fetch intervals for SNMP sections"),
        help=_(
            "This rule can be used to customize the data acquisition interval of SNMP based "
            "sections. This can be useful for cases where fetching the data takes close to or "
            "longer than the usual check interval or where it puts a lot of load on the target "
            "device. Note that it is strongly recommended to also adjust the actual "
            '<a href="wato.py?mode=edit_ruleset&varname=extra_service_conf%3Acheck_interval">check interval</a> '
            "in such cases to a number at least as high as the number you choose in this rule. "
            "This is especially important for counter-based checks such as the interface checks. A "
            "check interval which is shorter then the interval for fetching the data might result "
            "in misleading output (e.g. far too large interface throughputs) in such cases."
            "<br><br>"
            "All matching rules apply. If several of them list the same section, the first "
            "one decides its fetch interval."
        ),
        elements=[
            DualListChoice(
                title=_("Section"),
                help=_(
                    "You can only configure section names here, but not choose individual "
                    "check plug-ins. The reason for this is that the check plug-ins "
                    "themselves are not aware of whether or not they are processing SNMP based "
                    "data."
                ),
                choices=get_snmp_section_names,
            ),
            CascadingDropdown(
                choices=[
                    ("uncached", _("Fetch data every time"), FixedValue(None, totext="")),
                    (
                        "cached",
                        _("Fetch data every"),
                        TimeSpan(display=("minutes",), minvalue=1, default_value=1),
                    ),
                ],
            ),
        ],
    )


SnmpCheckInterval = HostRulespec(
    group=RulespecGroupAgentSNMP,
    match_type="all",
    name="snmp_check_interval",  # legacy name, kept for compatibility
    valuespec=_valuespec_snmp_fetch_interval,
)


def _valuespec_snmp_config_agent_sections() -> Dictionary:
    return Dictionary(
        title=_("Disabled or enabled sections (SNMP)"),
        help=_(
            "This option allows to omit individual sections from being fetched at all. "
            "As a result, associated Checkmk services may be entirely missing. "
            "However, some check plug-ins process multiple sections and their behavior may "
            "change if one of them is excluded. In such cases, you may want to disable "
            "individual sections, instead of the check plug-in itself. "
            "Furthermore, SNMP sections can supersede other SNMP sections in order to "
            "prevent duplicate services. By excluding a section which supersedes another one, "
            "the superseded section might become available. One such use case is the enforcing "
            "of 32-bit network interface counters (section <tt>if</tt>, superseded by "
            "<tt>if64</tt>) in case the 64-bit counters reported by the device are useless "
            "due to broken firmware."
            "<br><br>"
            "All matching rules apply. If several of them list the same section, the first "
            "one decides whether the section is disabled or enabled."
        ),
        elements=[
            (
                "sections_disabled",
                DualListChoice(
                    title=_("Disabled sections"),
                    choices=get_snmp_section_names,
                    rows=25,
                ),
            ),
            (
                "sections_enabled",
                DualListChoice(
                    title=_("Enabled sections"),
                    choices=get_snmp_section_names,
                    rows=25,
                ),
            ),
        ],
        validate=_validate_snmp_config_agent_sections,
        optional_keys=[],
    )


def _validate_snmp_config_agent_sections(value: Mapping[str, Any], varprefix: str) -> None:
    enabled_set = set(value.get("sections_enabled", ()))
    conflicts = enabled_set.intersection(value.get("sections_disabled", ()))
    if not conflicts:
        return

    raise MKUserError(
        varprefix,
        "%s %s"
        % (
            _("Section(s) cannot be disabled and enabled at the same time:"),
            ", ".join(sorted(conflicts)),
        ),
    )


SnmpExcludeSections = HostRulespec(
    group=RulespecGroupAgentSNMP,
    match_type="all",
    name="snmp_exclude_sections",
    valuespec=_valuespec_snmp_config_agent_sections,
)


def _snmpv3_contexts_to_valuespec(contexts: Sequence[str]) -> tuple[bool, list[str]]:
    # The default context is the empty context name, which a ListOfStrings cannot hold
    return "" in contexts, [c for c in contexts if c]


def _snmpv3_contexts_from_valuespec(value: tuple[bool, Sequence[str]]) -> list[str]:
    use_default, names = value
    return ([""] if use_default else []) + list(names)


def _validate_snmpv3_contexts(contexts: Sequence[str], varprefix: str) -> None:
    if not contexts:
        raise MKUserError(
            varprefix, _("Please select the default context or enter at least one context name.")
        )


def _valuespec_snmpv3_contexts() -> Tuple:
    return Tuple(
        title=_("SNMPv3 contexts to use in requests"),
        help=_(
            "By default, Checkmk does not use a specific context during SNMPv3 queries, "
            "but some devices are offering their information in different SNMPv3 contexts. "
            "This rule can be used to configure, based on hosts and SNMP sections, which SNMPv3 "
            "contexts Checkmk should ask for when getting information via SNMPv3. "
            "The default context is only queried if it is selected here. "
            "If several contexts return the same OIDs, only the data of the first context "
            "is used."
            "<br><br>"
            "All matching rules apply. For each section, the first rule that names it or "
            "applies to all SNMP sections is used."
        ),
        elements=[
            DropdownChoice(
                title=_("Section name"),
                choices=lambda: [(None, _("All SNMP sections"))] + get_snmp_section_names(),
            ),
            Transform(
                Tuple(
                    show_titles=False,
                    elements=[
                        Checkbox(
                            title=_("Default context"),
                            label=_("Query the default context (no context name)"),
                            true_label=_("Default context"),
                            false_label=_("No default context"),
                            default_value=True,
                        ),
                        ListOfStrings(
                            title=_("SNMP context names"),
                            allow_empty=True,
                            empty_text=_("No context names"),
                        ),
                    ],
                ),
                title=_("SNMP contexts"),
                to_valuespec=_snmpv3_contexts_to_valuespec,
                from_valuespec=_snmpv3_contexts_from_valuespec,
                validate=_validate_snmpv3_contexts,
            ),
            DropdownChoice(
                title=_("Error handling"),
                choices=lambda: [
                    ("stop_on_timeout", _("Stop SNMP processing on timeout")),
                    ("continue_on_timeout", _("Continue with other SNMP contexts on timeout")),
                ],
                help="You should not configure an unnecessarily large number of SNMP contexts, "
                "as this can lead to unnecessarily long runtimes due to accumulated timeouts.",
            ),
        ],
    )


Snmpv3Contexts = HostRulespec(
    group=RulespecGroupAgentSNMP,
    match_type="all",
    name="snmpv3_contexts",
    valuespec=_valuespec_snmpv3_contexts,
)


def _validate_max_cache_ages_and_validity_periods(
    params: Mapping[str, Any], varprefix: str
) -> None:
    global_max_cache_age = params.get("global_max_cache_age")
    global_period = params.get("global_validity", {}).get("period")
    _validate_max_cache_age_and_validity_period(global_max_cache_age, global_period, varprefix)

    for exemption in params.get("per_piggybacked_host", []):
        max_cache_age = exemption.get("max_cache_age")
        period = exemption.get("validity", {}).get("period", global_period)
        if max_cache_age == "global":
            _validate_max_cache_age_and_validity_period(global_max_cache_age, period, varprefix)
        else:
            _validate_max_cache_age_and_validity_period(max_cache_age, period, varprefix)


def _validate_max_cache_age_and_validity_period(
    max_cache_age: object, period: object, varprefix: str
) -> None:
    if isinstance(max_cache_age, int) and isinstance(period, int) and max_cache_age < period:
        raise MKUserError(varprefix, _("Maximum cache age must be greater than period."))


def _valuespec_piggybacked_host_files() -> Migrate:
    global_max_cache_age_uri = makeuri_contextless(
        request,
        [("varname", "piggyback_max_cachefile_age")],
        filename="global_settings.py",
    )

    global_max_cache_age_title = _(
        'Use maximum age from <a href="%(global_max_cache_age_uri)s">global settings</a>'
    ) % {"global_max_cache_age_uri": global_max_cache_age_uri}
    max_cache_age_title = _(
        'Use maximum age from <a href="%(global_max_cache_age_uri)s">global settings</a> or above'
    ) % {"global_max_cache_age_uri": global_max_cache_age_uri}

    return Migrate(
        valuespec=Dictionary(
            title=_("Processing of piggybacked host data"),
            optional_keys=[],
            elements=[
                ("global_max_cache_age", _vs_max_cache_age(global_max_cache_age_title)),
                ("global_validity", _vs_validity()),
                (
                    "per_piggybacked_host",
                    ListOf(
                        valuespec=Dictionary(
                            optional_keys=[],
                            elements=[
                                (
                                    "piggybacked_hostname_conditions",
                                    ListOf(
                                        title=_("Piggybacked host name conditions"),
                                        valuespec=CascadingDropdown(
                                            choices=(
                                                (
                                                    "exact_match",
                                                    _("Exact match"),
                                                    HostAddress(
                                                        allow_ipv4_address=False,
                                                        allow_ipv6_address=False,
                                                        size=40,
                                                        allow_empty=False,
                                                    ),
                                                ),
                                                (
                                                    "regular_expression",
                                                    _("Regular expression"),
                                                    RegExp(
                                                        mode=RegExp.prefix,
                                                        size=40,
                                                    ),
                                                ),
                                            ),
                                            orientation="horizontal",
                                        ),
                                        allow_empty=False,
                                        help=_(
                                            "Here, you can specify explicit piggybacked host names or "
                                            "regex patterns to match specific piggybacked host names."
                                        ),
                                    ),
                                ),
                                ("max_cache_age", _vs_max_cache_age(max_cache_age_title)),
                                ("validity", _vs_validity()),
                            ],
                        ),
                        title=_("Exemptions for piggybacked hosts (VMs, ...)"),
                        add_label=_("Add exception"),
                    ),
                ),
            ],
            help=_(
                "We assume that a source host is sending piggyback data every check interval "
                "by default. If this is not the case for some source hosts then the <b>Check_MK</b> "
                "and <b>Check_MK Discovery</b> services of the piggybacked hosts report "
                "<b>Got no information from host</b> resp. <b>vanished services</b> if the piggybacked "
                "data is missing within a check interval. "
                "This rule helps you to get more control over the piggybacked host data handling. "
                "This rule's condition is applied to the <b>source</b> hosts."
            ),
            validate=_validate_max_cache_ages_and_validity_periods,
        ),
        migrate=_migrate_piggybacked_host_files,
    )


def _vs_max_cache_age(max_cache_age_title: str) -> Alternative:
    return Alternative(
        title=_("Keep hosts while piggyback source sends piggyback data only for other hosts for"),
        elements=[
            FixedValue(
                value="global",
                title=max_cache_age_title,
                totext="",
            ),
            Age(
                title=_("Set maximum age"),
                default_value=3600,
            ),
        ],
    )


def _vs_validity() -> Dictionary:
    return Dictionary(
        title=_("Set period how long outdated piggyback data is treated as valid"),
        elements=[
            (
                "period",
                Age(
                    title=_("Period for outdated piggybacked host data"),
                    default_value=60,
                ),
            ),
            (
                "check_mk_state",
                MonitoringState(
                    title=_("Check_MK status of piggybacked host within this period"),
                    default_value=0,
                ),
            ),
        ],
        help=_(
            "If a source host does not send data for its piggybacked hosts at all "
            "or for single piggybacked hosts then a period can be set in order to "
            "treat outdated piggybacked host files/data as valid within this period. "
            "Moreover the status of the <b>Check_MK</b> service of these piggybacked "
            "hosts can be specified for this period."
        ),
    )


def _migrate_piggybacked_host_files(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(value)

    migrated_per_piggybacked_host_entries = []

    for per_piggybacked_host_entry in value["per_piggybacked_host"]:
        if "piggybacked_hostname_conditions" in per_piggybacked_host_entry:
            migrated_per_piggybacked_host_entries.append(per_piggybacked_host_entry)
            continue
        if migrated_piggybacked_hostname_conditions := list(
            _migrate_legacy_piggybacked_hostname_conditions(
                per_piggybacked_host_entry["piggybacked_hostname_expressions"]
            )
        ):
            migrated_per_piggybacked_host_entries.append(
                {
                    k: v
                    for k, v in per_piggybacked_host_entry.items()
                    if k != "piggybacked_hostname_expressions"
                }
                | {"piggybacked_hostname_conditions": migrated_piggybacked_hostname_conditions}
            )

    return value | {
        "per_piggybacked_host": migrated_per_piggybacked_host_entries,
    }


def _migrate_legacy_piggybacked_hostname_conditions(
    legacy_conditions: Iterable[object],
) -> Generator[tuple[Literal["exact_match"], str] | tuple[Literal["regular_expression"], str]]:
    for legacy_condition in legacy_conditions:
        try:
            yield _migrate_legacy_piggybacked_hostname_condition(legacy_condition)
        # we can skip such entries because they anyway never matched any hostname
        except MKUserError:
            continue


def _migrate_legacy_piggybacked_hostname_condition(
    legacy_condition: object,
) -> tuple[Literal["exact_match"], str] | tuple[Literal["regular_expression"], str]:
    if not isinstance(legacy_condition, str):
        raise TypeError(legacy_condition)
    # see werk 10491 regarding the "~"
    if legacy_condition.startswith("~"):
        return "regular_expression", legacy_condition[1:]
    HostAddress(
        allow_ipv4_address=False,
        allow_ipv6_address=False,
        size=40,
        allow_empty=False,
    ).validate_value(legacy_condition, "")
    return "exact_match", legacy_condition


PiggybackedHostFiles = HostRulespec(
    group=RulespecGroupAgentGeneralSettings,
    name="piggybacked_host_files",
    valuespec=_valuespec_piggybacked_host_files,
)
