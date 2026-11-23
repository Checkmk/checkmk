#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from logging import Logger
from typing import override

import cmk.utils.paths
from cmk.base import config as base_config
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import omd_site
from cmk.gui.config import active_config
from cmk.gui.crash_handler import create_gui_crash_report
from cmk.gui.exceptions import MKUserError
from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.gui.site_config import all_activation_sites
from cmk.gui.valuespec import ValueSpec
from cmk.gui.watolib.hosts_and_folders import Folder, make_folder_tree
from cmk.gui.watolib.pending_changes import (
    NoopPendingChangesStore,
    PendingChanges,
)
from cmk.gui.watolib.rulesets import Ruleset, RulesetCollection
from cmk.gui.watolib.rulespecs import FormSpecNotImplementedError, Rulespec
from cmk.rulesets.v1.form_specs import FormSpec
from cmk.update_config.internal import ExpiryVersion, UpdateAction
from cmk.update_config.lib import format_warning
from cmk.update_config.plugins.lib.rulesets import load_and_transform, RuleOutcome, SKIP_ACTION
from cmk.update_config.registry import update_action_registry


class UpdateRulesets(UpdateAction):
    @override
    def __call__(self, logger: Logger, *, debug: bool) -> None:
        loading_result = base_config.load(
            validate_hosts=True, omd_root=cmk.utils.paths.omd_root, debug=debug
        )
        pending_changes = PendingChanges(
            activation_sites=all_activation_sites(active_config.sites),
            local_site=omd_site(),
            acting_user=None,
            store=NoopPendingChangesStore(),
            hooks=(),
        )
        all_rulesets = load_and_transform(
            make_folder_tree(active_config),
            logger,
            pending_changes=pending_changes,
            use_new_descriptions_for=loading_result.loaded_config.use_new_descriptions_for,
            debug=debug,
        )
        validate_rule_values(logger, all_rulesets)
        all_rulesets.save(pprint_value=active_config.wato_pprint_config, debug=active_config.debug)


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


update_action_registry.register(
    UpdateRulesets(
        name="rulesets",
        title="Rulesets",
        sort_index=30,
        expiry_version=ExpiryVersion.NEVER,
    )
)
