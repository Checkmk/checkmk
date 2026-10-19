#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from logging import Logger
from typing import Final

from cmk.ccc.exceptions import MKGeneralException
from cmk.checkengine.plugins import CheckPluginName, SectionName
from cmk.gui.crash_handler import create_gui_crash_report
from cmk.gui.exceptions import MKUserError
from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.gui.valuespec import ValueSpec
from cmk.gui.watolib.hosts_and_folders import Folder, FolderTree
from cmk.gui.watolib.pending_changes import PendingChanges
from cmk.gui.watolib.rulesets import (
    AllRulesets,
    FolderPath,
    Rule,
    RuleConditions,
    Ruleset,
    RulesetCollection,
)
from cmk.gui.watolib.rulespecs import FormSpecNotImplementedError, Rulespec, rulespec_registry
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.ruleset_matcher.matcher import RulesetName, TagCondition
from cmk.ruleset_matcher.tags import TagGroupID
from cmk.rulesets.v1.form_specs import FormSpec
from cmk.update_config.lib import format_warning
from cmk.update_config.replaced_check_plugins import ALL_REPLACED_CHECK_PLUGINS
from cmk.utils.log import VERBOSE

# 3.0: metric backend -> data backend / telemetry metrics
REPLACED_RULESETS: Mapping[RulesetName, RulesetName] = {
    "checkgroup_parameters:custom_query_metric_backend_monitoring": (
        "checkgroup_parameters:telemetry_custom_service_monitoring"
    ),
    "static_checks:custom_query_metric_backend_monitoring": (
        "static_checks:telemetry_custom_service_monitoring"
    ),
    "checkgroup_parameters:telemetry_metrics_custom_query_monitoring": (
        "checkgroup_parameters:telemetry_custom_service_monitoring"
    ),
    "static_checks:telemetry_metrics_custom_query_monitoring": (
        "static_checks:telemetry_custom_service_monitoring"
    ),
    "checkgroup_parameters:metric_backend_omd": (
        "checkgroup_parameters:data_backend_telemetry_metrics_omd"
    ),
    "static_checks:metric_backend_omd": "static_checks:data_backend_telemetry_metrics_omd",
    # 3.0: fix the misspelled Eaton UPS environment rule set
    "checkgroup_parameters:eaton_enviroment": "checkgroup_parameters:eaton_environment",
    "static_checks:eaton_enviroment": "static_checks:eaton_environment",
    # 3.0: migrated to rulesets v1 (AgentConfig)
    "agent_exclude_sections": "agent_config:agent_exclude_sections",
}

# Please keep this functionality even if we currently don't have any replaced SNMP sections!
REPLACED_SNMP_SECTIONS: Mapping[SectionName, SectionName] = {
    # 3.0: fix the misspelled Eaton UPS environment section
    SectionName("ups_eaton_enviroment"): SectionName("ups_eaton_environment"),
}

RULESETS_LOOSING_THEIR_ITEM: Iterable[RulesetName] = {}

DEPRECATED_RULESET_PATTERNS: Sequence[re.Pattern] = ()

# Rulesets that are no longer registered; their stored rules are deleted
REMOVED_RULESETS: Iterable[RulesetName] = (
    # 3.0: deprecated by werk 14781
    RuleGroup.CheckgroupParameters("systemd_services"),
    RuleGroup.DiscoveryParameters("discovery_systemd_units_services_rules"),
    "discovery_systemd_units_services_rules",
    # 3.0: removed by werk 19340, use the BI special agent instead
    RuleGroup.ActiveChecks("bi_aggr"),
    # 3.0: removed with the kernel check by werk 18601
    RuleGroup.CheckgroupParameters("vm_counter"),
    RuleGroup.StaticChecks("vm_counter"),
    # 3.0: had no effect any more
    "non_inline_snmp_hosts",
)

SKIP_ACTION: Final = {
    # the valid choices for this ruleset are user-dependent (SLAs) and not even an admin can
    # see all of them
    RuleGroup.ExtraServiceConf("_sla_config"),
    # Validating the ignored checks ruleset does not make sense:
    # Invalid choices are the plugins that don't exist (anymore).
    # These do no harm, they are dropped upon rule edit. On the other hand, the plugin
    # could be missing only temporarily, so better not remove it.
    "ignored_checks",
    "snmp_exclude_sections",  # same as "ignored_checks".
    "snmp_check_interval",  # same as "ignored_checks".
}

SKIP_PREACTION: Final = SKIP_ACTION | {
    # validating a ruleset for static checks, where we want to replace the ruleset anyway,
    # does not work:
    # * the validation checks if there are checks which subscribe to that check group
    # * when replacing a ruleset, we have no check anymore subscribing to the old name
    # * in that case, the validation will always fail, so we skip it during update
    # * the rule validation with the replaced ruleset will happen after the replacing anyway again
    # see cmk.plugins.checkmk.update_config.pre_rulesets.validate_rule_values_before_update
    *{ruleset for ruleset in REPLACED_RULESETS if ruleset.startswith("static_checks:")},
    # Same situation, without a rename: the parameters are still a positional tuple until
    # the migrate_wmic_process_params action rewrites them, and that runs after this
    # pre-action. Validating them here can only ever fail.
    RuleGroup.StaticChecks("wmic_process"),
}


def load_and_transform(
    tree: FolderTree,
    logger: Logger,
    *,
    pending_changes: PendingChanges,
    use_new_descriptions_for: Mapping[str, bool],
    debug: bool,
) -> AllRulesets:
    all_rulesets, _outcomes = load_and_transform_with_outcomes(
        tree,
        logger,
        pending_changes=pending_changes,
        use_new_descriptions_for=use_new_descriptions_for,
        debug=debug,
    )
    return all_rulesets


def load_and_transform_with_outcomes(
    tree: FolderTree,
    logger: Logger,
    *,
    pending_changes: PendingChanges,
    use_new_descriptions_for: Mapping[str, bool],
    debug: bool,
) -> tuple[AllRulesets, Sequence[RuleOutcome | RulesetProblem]]:
    """load_and_transform, plus what the transformation of every rule value made of it"""
    all_rulesets = AllRulesets.load_all_rulesets(tree)

    if not use_new_descriptions_for.get("http", False):
        _force_old_http_service_description(all_rulesets)

    _delete_deprecated_wato_rulesets(
        logger,
        all_rulesets,
        DEPRECATED_RULESET_PATTERNS,
    )
    _delete_removed_wato_rulesets(
        logger,
        all_rulesets,
        REMOVED_RULESETS,
    )
    _transform_rulesets_loosing_item(
        logger,
        all_rulesets,
        RULESETS_LOOSING_THEIR_ITEM,
    )
    transform_replaced_wato_rulesets(
        tree,
        logger,
        all_rulesets,
        {**REPLACED_RULESETS, **_discovery_parameter_renames()},
    )
    transform_replaced_plugins(logger, all_rulesets)
    outcomes = list(transform_rule_values(all_rulesets))
    _log_transform_outcomes(logger, outcomes, raise_errors=debug)
    transform_remove_null_host_tag_conditions_from_rulesets(
        logger,
        all_rulesets,
        raise_errors=debug,
        pending_changes=pending_changes,
    )
    return all_rulesets, outcomes


def _discovery_parameter_renames() -> Mapping[RulesetName, RulesetName]:
    """Map legacy top-level `inventory_*_rules` / `discovery_*` ruleset names to their
    `discovery_parameters:<old>` equivalent, derived from the live rulespec registry.

    Customer configs from before the consolidation still contain entries like
    `inventory_df_rules = [...]`. After the rulespec rename, those entries surface as
    "unknown rulesets" until this transform moves them under the registered
    `discovery_parameters:inventory_df_rules` rulespec.
    """
    prefix = RuleGroup.DiscoveryParameters("")
    return {
        RulesetName(name.removeprefix(prefix)): RulesetName(name)
        for name in rulespec_registry
        if name.startswith(prefix)
    }


def _delete_deprecated_wato_rulesets(
    logger: Logger,
    all_rulesets: RulesetCollection,
    deprecated_ruleset_patterns: Sequence[re.Pattern],
) -> None:
    for ruleset_name in list(all_rulesets.get_rulesets()):
        if any(p.match(ruleset_name) for p in deprecated_ruleset_patterns):
            logger.log(VERBOSE, "Removing ruleset %(ruleset_name)s", {"ruleset_name": ruleset_name})
            all_rulesets.delete(ruleset_name)
            continue


def _delete_removed_wato_rulesets(
    logger: Logger,
    all_rulesets: RulesetCollection,
    removed_rulesets: Iterable[RulesetName],
) -> None:
    for folder_path, removed_ruleset_config in all_rulesets.get_unknown_rulesets().items():
        for ruleset_name in list(removed_ruleset_config.keys()):
            if ruleset_name in removed_rulesets:
                logger.log(
                    VERBOSE,
                    "Deleting removed ruleset %(ruleset_name)s",
                    {"ruleset_name": ruleset_name},
                )
                all_rulesets.delete_unknown(folder_path, ruleset_name)


def _transform_rulesets_loosing_item(
    logger: Logger,
    all_rulesets: RulesetCollection,
    rulesets_loosing_item: Iterable[str],
) -> None:
    for ruleset_name in rulesets_loosing_item:
        logger.log(
            VERBOSE, "Fixing items for ruleset %(ruleset_name)s", {"ruleset_name": ruleset_name}
        )
        for _folder, _index, rule in all_rulesets.get(
            f"checkgroup_parameters:{ruleset_name}"
        ).get_rules():
            rule.conditions = RuleConditions(
                host_folder=rule.conditions.host_folder,
                host_tags=rule.conditions.host_tags,
                host_label_groups=rule.conditions.host_label_groups,
                host_name=rule.conditions.host_name,
                service_description=None,
                service_label_groups=rule.conditions.service_label_groups,
            )
        for _folder, _index, rule in all_rulesets.get(f"static_checks:{ruleset_name}").get_rules():
            rule.value = (rule.value[0], None, rule.value[2])


def _force_old_http_service_description(all_rulesets: RulesetCollection) -> None:
    # relevant for update to 2.4

    # remove "http" from configuration/ add another update step
    if (
        not all_rulesets.exists("active_checks:http")
        or (http_ruleset := all_rulesets.get("active_checks:http")).is_empty()
    ):
        return

    for _, _, rule in http_ruleset.get_rules():
        if rule.value["name"].startswith("^"):
            continue

        rule.value["name"] = f"^HTTP {rule.value['name']}"


def transform_replaced_wato_rulesets(
    tree: FolderTree,
    logger: Logger,
    all_rulesets: RulesetCollection,
    replaced_rulesets: Mapping[RulesetName, RulesetName],
) -> None:
    _transform_replaced_unknown_rulesets(tree, logger, all_rulesets, replaced_rulesets)
    _transform_replaced_known_rulesets(logger, all_rulesets, replaced_rulesets)


def _transform_replaced_known_rulesets(
    logger: Logger,
    all_rulesets: RulesetCollection,
    replaced_rulesets: Mapping[RulesetName, RulesetName],
) -> None:
    deprecated_ruleset_names: set[RulesetName] = set()
    for ruleset_name, ruleset in all_rulesets.get_rulesets().items():
        if ruleset_name not in replaced_rulesets:
            continue

        new_ruleset = all_rulesets.get(replaced_rulesets[ruleset_name])

        logger.log(
            VERBOSE,
            "Replacing ruleset %(ruleset_name)s with %(new_ruleset_name)s",
            {"ruleset_name": ruleset_name, "new_ruleset_name": new_ruleset.name},
        )
        for folder, _folder_index, rule in ruleset.get_rules():
            new_ruleset.append_rule(folder, rule)

        deprecated_ruleset_names.add(ruleset_name)
    for deprecated_ruleset_name in deprecated_ruleset_names:
        all_rulesets.delete(deprecated_ruleset_name)


def _transform_replaced_unknown_rulesets(
    tree: FolderTree,
    logger: Logger,
    all_rulesets: RulesetCollection,
    replaced_rulesets: Mapping[RulesetName, RulesetName],
) -> None:
    deprecated_unknown_ruleset_names_per_folder: dict[FolderPath, set[RulesetName]] = {}
    for folder_path, ruleset_configs in all_rulesets.get_unknown_rulesets().items():
        folder = tree.folder(folder_path)
        deprecated_unknown_ruleset_names_per_folder[folder_path] = set()
        for ruleset_name, rule_specs in ruleset_configs.items():
            if ruleset_name not in replaced_rulesets:
                continue

            new_ruleset = all_rulesets.get(replaced_rulesets[ruleset_name])

            logger.log(
                VERBOSE,
                "Replacing ruleset %(ruleset_name)s with %(new_ruleset_name)s",
                {"ruleset_name": ruleset_name, "new_ruleset_name": new_ruleset.name},
            )
            for rule_spec in rule_specs:
                new_ruleset.append_rule(folder, Rule.from_config(folder, new_ruleset, rule_spec))

            deprecated_unknown_ruleset_names_per_folder[folder_path].add(ruleset_name)
    for (
        folder_path,
        deprecated_unknown_ruleset_names,
    ) in deprecated_unknown_ruleset_names_per_folder.items():
        for deprecated_unknown_ruleset_name in deprecated_unknown_ruleset_names:
            all_rulesets.delete_unknown(folder_path, deprecated_unknown_ruleset_name)


def transform_replaced_plugins(logger: Logger, all_rulesets: RulesetCollection) -> None:
    """Rename replaced check plug-ins and SNMP sections where rule values reference them by name

    The rules would otherwise refer to plug-ins and sections that no longer exist.
    """
    for ruleset_name, ruleset in all_rulesets.get_rulesets().items():
        for _folder, _index, rule in ruleset.get_rules():
            if (new_value := rename_replaced_plugins(ruleset_name, rule.value)) is rule.value:
                continue
            logger.log(
                VERBOSE,
                "Renaming replaced plug-ins in ruleset %(ruleset_name)s, rule %(rule_id)s",
                {"ruleset_name": ruleset_name, "rule_id": rule.id},
            )
            rule.value = new_value


def rename_replaced_plugins(
    ruleset_name: RulesetName,
    value: object,
    replaced_check_plugins: Mapping[CheckPluginName, CheckPluginName] = ALL_REPLACED_CHECK_PLUGINS,
    replaced_snmp_sections: Mapping[SectionName, SectionName] = REPLACED_SNMP_SECTIONS,
) -> object:
    """The rule value with the replaced check plug-ins and SNMP sections renamed

    Returns the original value unless a name was renamed, values of unexpected shape included.
    """
    plugins = {str(old): str(new) for old, new in replaced_check_plugins.items()}
    sections = {str(old): str(new) for old, new in replaced_snmp_sections.items()}
    match ruleset_name, value:
        case "ignored_checks", list() if (plugin_names := _renamed(value, plugins)) is not None:
            return plugin_names
        case "snmp_exclude_sections", dict():
            return _rename_excluded_sections(value, sections)
        case "snmp_check_interval", tuple((list() as section_names, interval)) if (
            renamed_sections := _renamed(section_names, sections)
        ) is not None:
            return renamed_sections, interval
        case "snmpv3_contexts", tuple((str() as section_name, contexts, timeout_policy)) if (
            section_name in sections
        ):
            return sections[section_name], contexts, timeout_policy
        case _, tuple((str() as plugin_name, item, params)) if (
            ruleset_name.startswith(RuleGroup.StaticChecks("")) and plugin_name in plugins
        ):
            return plugins[plugin_name], item, params
        case _:
            return value


def _rename_excluded_sections(
    value: Mapping[object, object], sections: Mapping[str, str]
) -> object:
    renamed: dict[object, object] = {}
    for key in ("sections_disabled", "sections_enabled"):
        section_names = value.get(key)
        if (
            isinstance(section_names, list)
            and (renamed_sections := _renamed(section_names, sections)) is not None
        ):
            renamed[key] = renamed_sections
    return {**value, **renamed} if renamed else value


def _renamed(names: Sequence[object], renames: Mapping[str, str]) -> list[object] | None:
    """The names with the replaced ones renamed, or None if there are none"""
    if not any(isinstance(name, str) and name in renames for name in names):
        return None
    return [renames.get(name, name) if isinstance(name, str) else name for name in names]


@dataclass(frozen=True)
class RuleOutcome:
    """What one of the update's stages (validation, transformation) made of a rule"""

    ruleset: Ruleset
    folder: Folder
    index: int
    """The rule's position among the ruleset's rules in the folder, zero-based"""
    rule: Rule
    problem: Exception | None
    """What the stage raised on the rule, None if it went through"""


@dataclass(frozen=True)
class RulesetProblem:
    """A ruleset whose definition fails, so none of its rules can be transformed"""

    ruleset: Ruleset
    error: Exception


def transform_rule_values(
    all_rulesets: RulesetCollection,
) -> Iterator[RuleOutcome | RulesetProblem]:
    """Migrate every rule's value to the current definition, in place

    One outcome per rule; a rule whose migration raises keeps its value.
    """
    for ruleset in all_rulesets.get_rulesets().values():
        try:
            value_model = ruleset.rulespec.value_model
        except Exception as exc:
            yield RulesetProblem(ruleset, exc)
            continue
        for folder, folder_index, rule in ruleset.get_rules():
            try:
                if isinstance(value_model, FormSpec):
                    visitor = get_visitor(
                        value_model, VisitorOptions(migrate_values=True, mask_values=False)
                    )
                    rule.value = visitor.to_disk(RawDiskData(rule.value))
                else:
                    rule.value = value_model.transform_value(rule.value)
            except Exception as exc:
                yield RuleOutcome(ruleset, folder, folder_index, rule, exc)
            else:
                yield RuleOutcome(ruleset, folder, folder_index, rule, None)


def transform_wato_rulesets_params(
    logger: Logger,
    all_rulesets: RulesetCollection,
    raise_errors: bool = False,
) -> Collection[RulesetName]:
    """Transform every rule value and log what fails.

    Returns the rulesets in which at least one rule was migrated.
    """
    return _log_transform_outcomes(
        logger, transform_rule_values(all_rulesets), raise_errors=raise_errors
    )


def _log_transform_outcomes(
    logger: Logger,
    outcomes: Iterable[RuleOutcome | RulesetProblem],
    *,
    raise_errors: bool,
) -> Collection[RulesetName]:
    migrated_rulesets = set()
    for outcome in outcomes:
        match outcome:
            case RulesetProblem(ruleset=ruleset, error=error):
                logger.error(
                    "ERROR: Failed to load Ruleset: %(ruleset_name)s. "
                    "There is likely an error in the implementation.",
                    {"ruleset_name": ruleset.name},
                    exc_info=error,
                )
                logger.error("This is the exception: ", exc_info=error)
            case RuleOutcome(
                problem=Exception() as problem,
                ruleset=ruleset,
                folder=folder,
                index=index,
                rule=rule,
            ):
                if raise_errors:
                    raise problem
                logger.error(
                    # The value is not logged, since it may contain secrets
                    "ERROR: Failed to transform rule: (Ruleset: %(ruleset_name)s, "
                    "Folder: %(folder)s, Rule: %(rule_index)d, ID: %(rule_id)s",
                    {
                        "ruleset_name": ruleset.name,
                        "folder": folder.path(),
                        "rule_index": index,
                        "rule_id": rule.id,
                    },
                    exc_info=problem,
                )
            case RuleOutcome(ruleset=ruleset):
                migrated_rulesets.add(ruleset.name)
    return migrated_rulesets


def _filter_out_null_host_tags(
    host_tags: Mapping[TagGroupID, TagCondition],
) -> dict[TagGroupID, TagCondition]:
    filtered_host_tags: dict[TagGroupID, TagCondition] = {}

    for tag_group, tag_id in host_tags.items():
        match tag_id:
            case {"$ne": cond} | {"$or": cond} | {"$nor": cond} | cond if cond is None:
                continue
            case _:
                filtered_host_tags[tag_group] = tag_id

    return filtered_host_tags


def transform_remove_null_host_tag_conditions_from_rulesets(
    logger: Logger,
    all_rulesets: RulesetCollection,
    *,
    raise_errors: bool,
    pending_changes: PendingChanges,
) -> Collection[RulesetName]:
    migrated_rulesets = set()
    for ruleset in all_rulesets.get_rulesets().values():
        for folder, folder_index, old_rule in ruleset.get_rules():
            host_tags = old_rule.get_rule_conditions().host_tags
            filtered_host_tags = _filter_out_null_host_tags(host_tags)
            null_tag_groups = host_tags.keys() - filtered_host_tags.keys()

            if not null_tag_groups:
                continue

            try:
                logger.warning(
                    "WARNING: Removing null host tag condition: "
                    "rule=%(ruleset_name)s(id=%(rule_id)s), tag_groups=%(tag_groups)s",
                    {
                        "ruleset_name": ruleset.name,
                        "rule_id": old_rule.id,
                        "tag_groups": null_tag_groups,
                    },
                )

                new_conditions = {"host_tags": {**filtered_host_tags}}
                new_rule_conditions = RuleConditions.from_config(folder.name(), new_conditions)
                new_rule = old_rule.clone(preserve_id=True)
                new_rule.update_conditions(new_rule_conditions)

                ruleset.edit_rule(old_rule, new_rule, pending_changes=pending_changes)
                migrated_rulesets.add(ruleset.name)
            except Exception:
                if raise_errors:
                    raise
                logger.exception(
                    # The value is not logged, since it may contain secrets
                    "ERROR: Failed to transform rule: (Ruleset: %(ruleset_name)s, "
                    "Folder: %(folder)s, Rule: %(rule_index)d, ID: %(rule_id)s",
                    {
                        "ruleset_name": ruleset.name,
                        "folder": folder.path(),
                        "rule_index": folder_index,
                        "rule_id": old_rule.id,
                    },
                )
    return migrated_rulesets


def validate_transformed_rule_values(all_rulesets: RulesetCollection) -> Iterator[RuleOutcome]:
    """Validate every transformed rule value against the current definition

    One outcome per rule. An MKUserError is a value the user can fix in the
    GUI, any other exception a broken migration or ruleset implementation.
    """
    for ruleset in all_rulesets.get_rulesets().values():
        if ruleset.name in SKIP_ACTION:
            continue

        # Note: the rule values in these rulesets are already transformed
        # "thanks" to the load_and_transform call from above..
        for folder, index, rule in ruleset.get_rules():
            try:
                _validate_rule_value(ruleset.rulespec, rule.value)
            except Exception as exc:
                yield RuleOutcome(ruleset, folder, index, rule, exc)
            else:
                yield RuleOutcome(ruleset, folder, index, rule, None)


class UnparsableRuleValue(Exception):
    pass


def _validate_rule_value(rulespec: Rulespec, value: object) -> None:
    try:
        form_spec = rulespec.form_spec
    except FormSpecNotImplementedError:
        _validate_valuespec_value(rulespec.valuespec, value)
    else:
        _validate_form_spec_value(form_spec, RawDiskData(value))


def _validate_form_spec_value[T](form_spec: FormSpec[T], value: RawDiskData) -> None:
    visitor = get_visitor(form_spec, VisitorOptions(migrate_values=False, mask_values=True))
    try:
        visitor.to_disk(value)
    except MKGeneralException as e:
        raise UnparsableRuleValue(str(e)) from e
    if validation_errors := visitor.validate(value):
        raise MKUserError(None, f"Validation errors: {validation_errors}")


def _validate_valuespec_value[T](valuespec: ValueSpec[T], value: T) -> None:
    try:
        valuespec.validate_datatype(value, "")
    except MKUserError as e:
        raise UnparsableRuleValue(str(e)) from e
    valuespec.validate_value(value, "")


def validate_rule_values(
    logger: Logger,
    all_rulesets: RulesetCollection,
) -> None:
    n_invalid, n_broken = 0, 0
    for outcome in validate_transformed_rule_values(all_rulesets):
        match outcome.problem:
            case None:
                continue
            case MKUserError() as excpt:
                n_invalid += 1
                logger.warning(
                    format_warning(
                        f"WARNING: Invalid rule configuration detected ({_make_rule_reference(outcome.ruleset, outcome.folder, outcome.index, excpt)})"
                    ),
                )
            case Exception() as excpt:
                n_broken += 1
                logger.warning(
                    format_warning(
                        f"WARNING: Exception in ruleset implementation detected ({_make_rule_reference(outcome.ruleset, outcome.folder, outcome.index, excpt)})"
                    ),
                    exc_info=excpt,
                )
                # the crash report is built from the exception being handled
                try:
                    raise excpt
                except Exception:
                    identity = create_gui_crash_report().ident_to_text()
                logger.warning(
                    "A crash report was generated with ID: %(crash_report_id)s",
                    {"crash_report_id": identity},
                )

    if n_invalid:
        logger.warning(
            format_warning(
                "Detected %(n_invalid)s issue(s) in configured rules.\n"
                "To correct these issues, we recommend to open the affected rules in the GUI.\n"
                "Upon attempting to save them, any problematic fields will be highlighted."
            ),
            {"n_invalid": n_invalid},
        )
    if n_broken:
        logger.warning(
            format_warning(
                "Detected %(n_broken)s issue(s) in loaded rulesets. This is a problem with the "
                "plug-in implementation. It needs to be addressed by the maintainers. Please "
                "review the crashes in the crash reports page to help fix the issues. "
                "Until all issues are resolved, we recommend disabling the affected rules."
            ),
            {"n_broken": n_broken},
        )


def _make_rule_reference(ruleset: Ruleset, folder: Folder, index: int, excpt: Exception) -> str:
    return (
        f"Ruleset: {ruleset.name}, Title: {ruleset.title()}, Folder: {folder.path()},\n"
        f"Rule nr: {index}, Exception: {excpt}"
    )
