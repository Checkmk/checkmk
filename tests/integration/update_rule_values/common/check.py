#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Every value a ruleset of a base version can hold has to survive the update.

write_rules stores the merged datasets' values as rules of a folder of the
fake site, update_rules puts them through the stages of cmk-update-config in
process (the pre-flight's validation, the update actions that rewrite rules
before the rulesets action, the transformation, the validation of what came
out) and says where the rules ended up, and violations judges that by the
tables in gaps.py, per value: a value carries the base versions that wrote
it, an entry of a table covers it if the entry applies to every one of them.
"""

import inspect
import logging
import traceback
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, override

from cmk.ccc.site import omd_site
from cmk.ccc.version import Edition
from cmk.gui.config import active_config, Config
from cmk.gui.request_globals import set_global_vars
from cmk.gui.session_context import SuperUserContext
from cmk.gui.site_config import all_activation_sites
from cmk.gui.watolib.hosts_and_folders import FolderTree, make_folder_tree
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges
from cmk.gui.watolib.rulesets import AllRulesets, Ruleset
from cmk.gui.watolib.rulespecs import rulespec_registry
from cmk.gui.watolib.sample_config import USE_NEW_DESCRIPTIONS_FOR_SETTING
from cmk.ruleset_matcher.matcher import RuleSpec
from cmk.update_config.internal import UpdateAction
from cmk.update_config.plugins.actions.rulesets import validate_transformed_rule_values
from cmk.update_config.plugins.lib.rulesets import (
    load_and_transform_with_outcomes,
    REPLACED_RULESETS,
    RuleOutcome,
    RulesetProblem,
)
from cmk.update_config.plugins.pre_actions.rulesets import validate_rule_values_before_update
from cmk.update_config.registry import update_action_registry
from cmk.utils.plugin_loader import load_plugins_with_exceptions
from cmk.utils.redis import disable_redis
from tests.integration.update_rule_values.common.dataset import Drop, Merged, Versions
from tests.integration.update_rule_values.common.gaps import ExpectedReport, Gap, TABLES, Tables

logger = logging.getLogger(__name__)

RULE_VALUES_FOLDER: Final = "rule_values"
"""The Setup folder holding one rule per value a ruleset can store"""

SENTINEL_FOLDER: Final = "rule_values_sentinel"
"""The Setup folder holding one rule every stage of the update must report"""

SENTINEL_RULESET: Final = "checkgroup_parameters:cpu_load"
SENTINEL_VALUE: Final = "not a dictionary"
"""A string where a valuespec Dictionary is expected trips every stage: the
pre-flight's validation (TypeError in transform_value), the transformation (the
same TypeError) and the validation (MKUserError from validate_datatype). A
stage that does not report it any more yields nothing for every rule."""

PRE_FLIGHT: Final = "pre-flight validation"
TRANSFORMATION: Final = "transformation"
VALIDATION: Final = "validation"
STAGES: Final = (PRE_FLIGHT, TRANSFORMATION, VALIDATION)

RULESETS_ACTION: Final = "rulesets"
"""The update action that transforms and validates every rule (sort index 30)"""

RULE_REWRITING_ACTIONS: Final = frozenset(
    {
        "migrate_snmp_backend_values",
        "drop_invalid_ssc_rules",
        "migrate_wmic_process_params",
        "migrate_notification_proxy_credentials",
        "migrate_custom_query_rules",  # ultimate and cloud only
    }
)
"""The update actions that rewrite rules before the rulesets action sees them;
update_rules runs them between the pre-flight and the transformation, as the
real update does. test_rule_values.py checks the set against the registry."""

ACTIONS_NOT_RUN: Final[Mapping[str, str]] = {
    "warn_obsolete_hivemanager_ng_rules": "only warns about rules, never changes one",
}
"""Actions before the rulesets action that load the rulesets but leave them be"""

RATIONALE: Final = """A site updated from the base version has rules with exactly these
values in its rules.mk. cmk-update-config migrates every one of them through the
current ruleset definition and validates the result; what fails there is a rule the user
loses on update.

How to resolve this failure:

* A stage reports an invalid rule or a broken ruleset: the form spec's `migrate` (or the
  valuespec's `Migrate`) does not handle a shape the base release wrote. Fix the
  migration. The dataset holds the values the base release stored (see
  tests/integration/update_rule_values/dataset/README.md for reading it).

* The ruleset is unknown to the update or its rules vanished: tell cmk-update-config what
  to do with the stored rules in cmk/update_config/plugins/lib/rulesets.py
  (REPLACED_RULESETS, REMOVED_RULESETS or DEPRECATED_RULESET_PATTERNS).

* The base release's own definition rejects a value its form offers: that release's
  migration or validation is broken for a shape the form writes. Fix it there; the
  dataset names the ruleset and the reason under "dropped".

* The update reports the rule on purpose (a werk says so) and the base value has the
  shape the werk is about: list the message in KNOWN_UPDATE_REPORTS in gaps.py with a
  predicate on the value.

* The migration is right and the rejection is a known gap a ticket tracks: list the
  ruleset in gaps.py with the ticket."""


@dataclass(frozen=True)
class Problem:
    """What one stage of the update raised on a rule"""

    ruleset: str
    index: int | None
    """The rule's position among the ruleset's rules in the folder, zero-based;
    None when the whole ruleset is broken"""
    stage: str
    error: str

    @override
    def __str__(self) -> str:
        where = "the ruleset" if self.index is None else f"Rule nr: {self.index}"
        return f"{self.stage}, {where}: {self.error}"


@dataclass(frozen=True)
class Outcome:
    """What the update made of the rules of one folder"""

    problems: Mapping[str, Sequence[Problem]]
    """By ruleset, in the order of the stages"""
    kept: Mapping[str, int]
    """Rules the folder holds under rulesets the update knows, by ruleset"""
    unknown: Mapping[str, int]
    """Rules the folder holds under rulesets it does not, by ruleset"""
    values: Mapping[str, Sequence[object]]
    """The transformed values, by ruleset in the order of its rules"""
    crashes: Sequence[str] = ()
    """Stages that raised what the update does not catch per rule, see _crash"""


def write_rules(config: Config, folder: str, rulesets: Mapping[str, Sequence[object]]) -> None:
    """One rule per value, in the folder's rules.mk, in the shape the site writes"""
    folder_dir = Path(_tree(config).get_root_dir()) / folder
    folder_dir.mkdir(parents=True, exist_ok=True)
    (folder_dir / "rules.mk").write_text(
        "".join(
            Ruleset.format_raw_value(
                name,
                [_rule(name, index, value) for index, value in enumerate(values)],
                is_optional=True,
                pprint_value=False,
            )
            for name, values in sorted(rulesets.items())
        )
    )


def _rule(ruleset: str, index: int, value: object) -> RuleSpec[object]:
    return {
        "id": f"{ruleset}-{index}",
        "value": value,
        "condition": {},
        "options": {"description": f"{ruleset} #{index}"},
    }


def _tree(config: Config) -> FolderTree:
    with disable_redis():
        return make_folder_tree(config)


def update_actions(edition: Edition) -> Sequence[UpdateAction]:
    """The edition's registered update actions, loaded as cmk-update-config loads them"""
    packages = [
        "cmk.update_config.plugins.actions",
        *(
            []
            if edition is Edition.COMMUNITY
            else ["cmk.update_config.nonfree.pro.plugins.actions"]
        ),
        *(
            ["cmk.update_config.nonfree.ultimate.plugins.actions"]
            if edition in (Edition.ULTIMATE, Edition.ULTIMATEMT)
            else []
        ),
        *(["cmk.update_config.nonfree.cloud.plugins.actions"] if edition is Edition.CLOUD else []),
    ]
    for package in packages:
        for plugin, exc in load_plugins_with_exceptions(package):
            raise RuntimeError(f"update action plug-in {plugin} fails to load") from exc
    return sorted(update_action_registry.values(), key=lambda action: action.sort_index)


def actions_loading_rulesets_before(actions: Sequence[UpdateAction]) -> Sequence[str]:
    """The names of the actions before the rulesets action whose code loads the rulesets"""
    rulesets_action = next(action for action in actions if action.name == RULESETS_ACTION)
    return [
        action.name
        for action in actions
        if action.sort_index < rulesets_action.sort_index
        and "load_all_rulesets"
        in inspect.getsource(inspect.getmodule(type(action)) or type(action))
    ]


def ruleset_renames() -> Mapping[str, str]:
    """The ruleset names the update replaces, old to new: its table, and the
    discovery rulesets it moves under their prefix (the same derivation as
    _discovery_parameter_renames in the update's library)"""
    prefix = "discovery_parameters:"
    return {
        **REPLACED_RULESETS,
        **{
            name.removeprefix(prefix): name for name in rulespec_registry if name.startswith(prefix)
        },
    }


def update_rules(config: Config, edition: Edition) -> Mapping[str, Outcome]:
    """Put every rule of the fake site through the update's stages, in process

    By folder. Needs a request context and the check information in place.
    The pre-flight sees the rules as written; then the actions that rewrite
    rules before the rulesets action run on the files, as in the real update;
    then the transformation and the validation of the rulesets action.
    """
    tree = _tree(config)
    problems: dict[str, dict[str, list[Problem]]] = {}
    crashes: dict[str | None, list[str]] = {}

    def note(
        folder: str, ruleset: str, index: int | None, stage: str, error: BaseException
    ) -> None:
        problems.setdefault(folder, {}).setdefault(ruleset, []).append(
            Problem(ruleset, index, stage, f"{type(error).__name__}: {error}")
        )

    for checked in _until_crash(
        PRE_FLIGHT,
        validate_rule_values_before_update(logger, AllRulesets.load_all_rulesets(tree)),
        crashes,
    ):
        if checked.problem is not None:
            note(
                checked.folder.path(),
                checked.ruleset.name,
                checked.index,
                PRE_FLIGHT,
                checked.problem,
            )

    # The real update runs its actions as the superuser with the request's globals set
    # (cmk/update_config/main.py); the forms' permission checks and themes need that.
    with SuperUserContext():
        set_global_vars()
        for action in update_actions(edition):
            if action.name in RULE_REWRITING_ACTIONS:
                action(logger, debug=True)
        try:
            transformed, outcomes = load_and_transform_with_outcomes(
                tree,
                logger,
                pending_changes=PendingChanges(
                    activation_sites=all_activation_sites(active_config.sites),
                    local_site=omd_site(),
                    acting_user=None,
                    store=NoopPendingChangesStore(),
                    hooks=(),
                ),
                # What a site that never changed the setting loads: the defaults.
                use_new_descriptions_for=USE_NEW_DESCRIPTIONS_FOR_SETTING[
                    "use_new_descriptions_for"
                ],
                debug=False,
            )
        except Exception as exc:
            # Nothing to validate or to count after this: the shard's other findings are gone.
            raise AssertionError(_crash(TRANSFORMATION, exc, None)) from exc
        validated_outcomes = list(
            _until_crash(VALIDATION, validate_transformed_rule_values(transformed), crashes)
        )
    for step in outcomes:
        match step:
            case RulesetProblem(ruleset=ruleset, error=error):
                for folder in {f.path() for f, _index, _rule in ruleset.get_rules()}:
                    note(folder, ruleset.name, None, TRANSFORMATION, error)
            case RuleOutcome(problem=Exception() as error):
                note(step.folder.path(), step.ruleset.name, step.index, TRANSFORMATION, error)
            case RuleOutcome():
                pass

    for validated in validated_outcomes:
        if validated.problem is not None:
            note(
                validated.folder.path(),
                validated.ruleset.name,
                validated.index,
                VALIDATION,
                validated.problem,
            )

    folders = (
        set(problems)
        | {
            f.path()
            for ruleset in transformed.get_rulesets().values()
            for f, _i, _r in ruleset.get_rules()
        }
        | set(transformed.get_unknown_rulesets())
    )
    return {
        folder: _outcome(
            transformed,
            folder,
            problems.get(folder, {}),
            [*crashes.get(folder, []), *crashes.get(None, [])],
        )
        for folder in folders
    }


_UNCAUGHT: Final = (
    "cmk-update-config catches MKUserError, AssertionError, ValueError, TypeError and"
    " RegexFutureWarning per rule (_validation_problem in"
    " cmk/update_config/plugins/pre_actions/rulesets.py) and aborts on anything else, so"
    " the real update aborts here as well: a product finding, not a gap"
)


def _until_crash(
    stage: str, outcomes: Iterator[RuleOutcome], crashes: dict[str | None, list[str]]
) -> Iterator[RuleOutcome]:
    """The stage's outcomes up to an exception the update does not catch per rule

    The crash is recorded for the folder of the rule the stage reached last
    (None: before any), with the rule it reached, since the traceback does not
    name the one it was on; the other stages still run.
    """
    last: RuleOutcome | None = None
    try:
        for outcome in outcomes:
            last = outcome
            yield outcome
    except Exception as exc:
        crashes.setdefault(None if last is None else last.folder.path(), []).append(
            _crash(stage, exc, last)
        )


def _crash(stage: str, exc: Exception, last: RuleOutcome | None) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    where = f" at {frames[-1].filename}:{frames[-1].lineno}" if frames else ""
    reached = (
        "before any rule"
        if last is None
        else f"right after {last.ruleset.name} rule nr {last.index} in folder"
        f" {last.folder.path()!r} (the next rule in rules.mk order is the suspect)"
    )
    return f"the {stage} crashed with {exc!r}{where}, {reached}; {_UNCAUGHT}"


def _outcome(
    all_rulesets: AllRulesets,
    folder: str,
    problems: Mapping[str, Sequence[Problem]],
    crashes: Sequence[str],
) -> Outcome:
    kept: dict[str, int] = {}
    values: dict[str, Sequence[object]] = {}
    for name, ruleset in all_rulesets.get_rulesets().items():
        rules = sorted(
            (index, rule) for f, index, rule in ruleset.get_rules() if f.path() == folder
        )
        if rules:
            kept[name] = len(rules)
            values[name] = [rule.value for _index, rule in rules]
    unknown = {
        name: len(rules)
        for name, rules in all_rulesets.get_unknown_rulesets().get(folder, {}).items()
    }
    return Outcome(problems=problems, kept=kept, unknown=unknown, values=values, crashes=crashes)


def violations(
    merged: Merged,
    first: Outcome,
    second: Outcome,
    sentinel_problems: Mapping[str, Sequence[Problem]],
    tables: Tables = TABLES,
    renames: Mapping[str, str] | None = None,
) -> Sequence[str]:
    """What is wrong with how the update treated the values, see RATIONALE

    `first` is the update of the merged datasets' values, `second` the update
    of what came out of it (the migrations must be idempotent),
    `sentinel_problems` what the stages reported about the sentinel folder,
    `tables` what is known (gaps.py; a test passes its own), `renames` the
    ruleset names the update replaces (ruleset_renames): the update reports
    such a ruleset under its new name, the tables are keyed by it.

    Every report concerns the versions that wrote the value (a whole ruleset:
    every version of its values). An entry of a table covers a report if it
    applies to all of them, and is stale if it applies to a version that wrote
    values of the ruleset and no report of the ruleset concerns one of those.
    """
    merged = _renamed(merged, renames or {})
    edition = merged.edition
    injected = {name: frozenset().union(*origins) for name, origins in merged.origins.items()}
    counts = {name: len(values) for name, values in merged.rulesets.items()}
    expected = tables.known_update_reports
    problems, observed = _without_expected(first.problems, merged, merged.rulesets, expected)
    problems_of_rerun, observed_in_rerun = _without_expected(
        second.problems, merged, first.values, expected
    )
    observed |= observed_in_rerun
    changed_again = _changed_again(first.values, second.values, merged)
    unknown = {
        name: [_Hit(injected[name], f"{count} rule(s)")] for name, count in first.unknown.items()
    }
    dropped = {
        name: [_Hit(drop.versions, drop.reason) for drop in drops]
        for name, drops in merged.dropped.items()
    }
    # The reports left after the ones the update makes on purpose, and the values
    # a second update changes again: a gap that shows up as neither is stale.
    all_reports = {
        name: [
            *problems.get(name, []),
            *problems_of_rerun.get(name, []),
            *changed_again.get(name, []),
        ]
        for name in {*problems, *problems_of_rerun, *changed_again}
    }
    return [
        *first.crashes,
        *(f"on the second update: {crash}" for crash in second.crashes),
        *_sentinel_violations(sentinel_problems),
        *_unexpected(
            problems,
            tables.known_update_gaps,
            edition,
            "the update reports {n} problem(s), e.g.: {first}",
        ),
        *_unexpected(
            {name: m for name, m in problems_of_rerun.items() if name not in problems},
            tables.known_update_gaps,
            edition,
            "a second update of the updated rules reports what the first did not: {first}",
        ),
        *_unexpected(
            changed_again,
            tables.known_update_gaps,
            edition,
            "a second update changes the transformed values again, the migration is"
            " not idempotent, e.g. {first}",
        ),
        *_unexpected(
            unknown,
            tables.removed_without_handling,
            edition,
            "the update left {first} behind as unknown ruleset",
        ),
        *_vanished(counts, first, tables),
        *_unexpected(
            dropped,
            tables.rejected_by_the_base_release,
            edition,
            "the base release's own definition rejects a value: {first}",
        ),
        # A gap only the second update reports is not stale either.
        *_stale("KNOWN_UPDATE_GAPS", tables.known_update_gaps, edition, injected, all_reports),
        *(
            f"{report.message!r} is listed in KNOWN_UPDATE_REPORTS ({report.reason}) but the"
            " update does not report it for any rule it applies to any more: remove the entry"
            " or limit it to the editions and base versions it applies to."
            for report in expected
            if any(report.applies(edition, v) for v in injected.get(report.ruleset, ()))
            and (report.ruleset, report.message) not in observed
        ),
        *_stale(
            "REMOVED_WITHOUT_HANDLING", tables.removed_without_handling, edition, injected, unknown
        ),
        *_stale(
            "REJECTED_BY_THE_BASE_RELEASE",
            tables.rejected_by_the_base_release,
            edition,
            injected,
            dropped,
        ),
    ]


@dataclass(frozen=True)
class _Hit:
    """A report of the update about a ruleset, and the versions of the value it concerns"""

    versions: Versions
    message: str

    @override
    def __str__(self) -> str:
        return f"{self.message} [value of {', '.join(sorted(self.versions))}]"


def _sentinel_violations(reported: Mapping[str, Sequence[Problem]]) -> Iterator[str]:
    seen = {problem.stage for problem in reported.get(SENTINEL_RULESET, [])}
    if missing := [stage for stage in STAGES if stage not in seen]:
        yield (
            f"the {', '.join(missing)} did not report the sentinel rule in folder"
            f" {SENTINEL_FOLDER!r}: a stage that reports nothing hides every broken rule"
            f" (reported: {reported})"
        )


def _unexpected(
    reported: Mapping[str, Sequence[_Hit]], table: Mapping[str, Gap], edition: str, message: str
) -> Sequence[str]:
    """The reports no entry of the table covers, one line per ruleset"""
    lines = []
    for name, hits in sorted(reported.items()):
        gap = table.get(name)
        uncovered = [
            hit for hit in hits if gap is None or not gap.covers(edition, hit.versions, hit.message)
        ]
        if uncovered:
            lines.append(f"{name}: " + message.format(n=len(uncovered), first=uncovered[0]))
    return lines


def _stale(
    table_name: str,
    table: Mapping[str, Gap],
    edition: str,
    injected: Mapping[str, Versions],
    reported: Mapping[str, Sequence[_Hit]],
) -> Sequence[str]:
    """Entries of a gap table the update does not trip over any more

    A report the entry's message does not match does not keep it alive.
    """
    lines = []
    for name, gap in sorted(table.items()):
        covered = {v for v in injected.get(name, ()) if gap.applies(edition, v)}
        if covered and not any(
            hit.versions & covered and gap.matches(hit.message) for hit in reported.get(name, [])
        ):
            lines.append(
                f"{name} is listed in {table_name} ({gap.description}) but the update handles"
                f" the values of {', '.join(sorted(covered))}: remove the entry or limit it to"
                " the editions and base versions it applies to."
            )
    return lines


def _renamed(merged: Merged, renames: Mapping[str, str]) -> Merged:
    """The merge with every ruleset the update renames under its new name"""
    if not any(name in renames for name in (*merged.rulesets, *merged.dropped)):
        return merged
    rulesets: dict[str, list[object]] = {}
    origins: dict[str, list[Versions]] = {}
    dropped: dict[str, list[Drop]] = {}
    for name, values in merged.rulesets.items():
        rulesets.setdefault(renames.get(name, name), []).extend(values)
        origins.setdefault(renames.get(name, name), []).extend(merged.origins[name])
    for name, drops in merged.dropped.items():
        dropped.setdefault(renames.get(name, name), []).extend(drops)
    return Merged(
        edition=merged.edition,
        versions=merged.versions,
        rulesets=rulesets,
        origins=origins,
        dropped=dropped,
    )


def _versions_of(merged: Merged, name: str, index: int | None) -> Versions:
    """The versions that wrote the value, every version of the ruleset's values
    for a report about the whole ruleset or an index out of range"""
    origins = merged.origins.get(name, [])
    if index is not None and 0 <= index < len(origins):
        return origins[index]
    return frozenset().union(*origins)


def _changed_again(
    first: Mapping[str, Sequence[object]], second: Mapping[str, Sequence[object]], merged: Merged
) -> Mapping[str, Sequence[_Hit]]:
    """The rulesets whose transformed values a second transformation changes, with
    the first change as an example"""
    changes: dict[str, Sequence[_Hit]] = {}
    for name, values in sorted(first.items()):
        for index, (before, after) in enumerate(zip(values, second.get(name, []), strict=False)):
            if before != after:
                changes[name] = [
                    _Hit(
                        _versions_of(merged, name, index),
                        f"Rule nr: {index}: {before!r:.300} -> {after!r:.300}",
                    )
                ]
                break
        else:
            if len(second.get(name, [])) != len(values):
                changes[name] = [
                    _Hit(
                        _versions_of(merged, name, None),
                        f"{len(values)} rules before, {len(second.get(name, []))} after",
                    )
                ]
    return changes


def _without_expected(
    reported: Mapping[str, Sequence[Problem]],
    merged: Merged,
    values: Mapping[str, Sequence[object]],
    expected: Sequence[ExpectedReport],
) -> tuple[Mapping[str, Sequence[_Hit]], set[tuple[str, str]]]:
    """The reports minus those the update makes on purpose about a rule whose
    value has the shape the report is about, and (ruleset, message) of the ones removed"""
    kept: dict[str, list[_Hit]] = {}
    observed: set[tuple[str, str]] = set()
    for name, problems in reported.items():
        for problem in problems:
            versions = _versions_of(merged, name, problem.index)
            if (
                report := _expected_report(
                    problem, merged.edition, versions, values.get(name, []), expected
                )
            ) is None:
                kept.setdefault(name, []).append(_Hit(versions, str(problem)))
            else:
                observed.add((report.ruleset, report.message))
    return kept, observed


def _expected_report(
    problem: Problem,
    edition: str,
    versions: Versions,
    ruleset_values: Sequence[object],
    expected: Sequence[ExpectedReport],
) -> ExpectedReport | None:
    if problem.index is None or not 0 <= problem.index < len(ruleset_values):
        return None
    value = ruleset_values[problem.index]
    return next(
        (
            report
            for report in expected
            if report.ruleset == problem.ruleset
            and report.message in problem.error
            and all(report.applies(edition, v) for v in versions)
            and report.applies_to(value)
        ),
        None,
    )


def _vanished(injected: Mapping[str, int], outcome: Outcome, tables: Tables) -> Sequence[str]:
    deleted = {
        name
        for name in injected
        if name in tables.removed_rulesets
        or any(pattern.match(name) for pattern in tables.deprecated_ruleset_patterns)
    }
    n_injected = sum(count for name, count in injected.items() if name not in deleted)
    n_kept = sum(outcome.kept.values()) + sum(outcome.unknown.values())
    if n_kept == n_injected:
        return []
    missing = sorted(
        name
        for name in injected
        if name not in outcome.kept and name not in outcome.unknown and name not in deleted
    )
    return [
        (
            f"{n_injected - n_kept} of the {n_injected} rules vanished in the update;"
            f" rulesets of the dataset without rules after it: {missing}"
        )
    ]
