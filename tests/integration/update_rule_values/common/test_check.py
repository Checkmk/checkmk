#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The judgement of the rule value check, on synthetic outcomes: every table
entry can cover a report and can go stale, see violations."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace

import pytest

from cmk.ccc.version import Edition
from tests.integration.update_rule_values.common.check import (
    Outcome,
    PRE_FLIGHT,
    Problem,
    SENTINEL_RULESET,
    STAGES,
    TRANSFORMATION,
    VALIDATION,
    violations,
)
from tests.integration.update_rule_values.common.dataset import Drop, Merged
from tests.integration.update_rule_values.common.gaps import (
    ExpectedReport,
    Gap,
    KNOWN_UPDATE_GAPS,
    KNOWN_UPDATE_REPORTS,
    REJECTED_BY_THE_BASE_RELEASE,
    REMOVED_WITHOUT_HANDLING,
    Tables,
)

PRO = Edition.PRO.long
OLD, NEW = "2.5.0", "2.5.0p17"
RULESET = "checkgroup_parameters:example"

EMPTY = Tables(
    known_update_gaps={},
    removed_without_handling={},
    rejected_by_the_base_release={},
    known_update_reports=(),
    removed_rulesets=(),
    deprecated_ruleset_patterns=(),
)


def _merged(
    rulesets: Mapping[str, Sequence[object]] | None = None,
    origins: Mapping[str, Sequence[frozenset[str]]] | None = None,
    dropped: Mapping[str, Sequence[Drop]] | None = None,
) -> Merged:
    rulesets = {RULESET: [{"levels": (1, 2)}, {"levels": (3, 4)}]} if rulesets is None else rulesets
    return Merged(
        edition=PRO,
        versions=frozenset({OLD, NEW}),
        rulesets=rulesets,
        origins=origins
        or {name: [frozenset({OLD, NEW})] * len(values) for name, values in rulesets.items()},
        dropped=dropped or {},
    )


def _outcome(
    merged: Merged,
    problems: Mapping[str, Sequence[Problem]] | None = None,
    values: Mapping[str, Sequence[object]] | None = None,
    unknown: Mapping[str, int] | None = None,
    crashes: Sequence[str] = (),
) -> Outcome:
    values = merged.rulesets if values is None else values
    return Outcome(
        problems=problems or {},
        kept={name: len(v) for name, v in values.items()},
        unknown=unknown or {},
        values=values,
        crashes=crashes,
    )


def _sentinel() -> Mapping[str, Sequence[Problem]]:
    return {SENTINEL_RULESET: [Problem(SENTINEL_RULESET, 0, stage, "boom") for stage in STAGES]}


def _problem(index: int | None, error: str = "MKUserError: refused") -> Problem:
    return Problem(RULESET, index, PRE_FLIGHT, error)


def _judge(
    merged: Merged,
    first: Outcome,
    second: Outcome | None = None,
    tables: Tables = EMPTY,
    sentinel_problems: Mapping[str, Sequence[Problem]] | None = None,
    renames: Mapping[str, str] | None = None,
) -> Sequence[str]:
    return violations(
        merged,
        first,
        second or _outcome(merged),
        _sentinel() if sentinel_problems is None else sentinel_problems,
        tables,
        renames,
    )


def test_clean_update_has_no_violations() -> None:
    merged = _merged()
    assert _judge(merged, _outcome(merged)) == []


def test_problem_without_entry_is_a_finding() -> None:
    merged = _merged()
    (line,) = _judge(merged, _outcome(merged, problems={RULESET: [_problem(0)]}))
    assert line.startswith(f"{RULESET}: the update reports 1 problem(s)")
    assert "MKUserError: refused" in line


def test_gap_covers_the_report_it_names() -> None:
    merged = _merged()
    tables = Tables(
        **{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known", messages=("refused",))}}
    )
    assert _judge(merged, _outcome(merged, problems={RULESET: [_problem(0)]}), tables=tables) == []


def test_gap_does_not_cover_another_report_of_the_ruleset() -> None:
    merged = _merged()
    tables = Tables(
        **{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known", messages=("refused",))}}
    )
    lines = _judge(
        merged, _outcome(merged, problems={RULESET: [_problem(0, "KeyError: 'x'")]}), tables=tables
    )
    assert [line.startswith(RULESET) for line in lines] == [True, True]
    assert "reports 1 problem(s)" in lines[0]
    assert "listed in KNOWN_UPDATE_GAPS" in lines[1] and "remove the entry" in lines[1]


def test_report_under_the_new_name_of_a_renamed_ruleset_is_judged_by_it() -> None:
    merged = _merged(rulesets={"old_name": [{"x": 1}]})
    problems = {RULESET: [_problem(0)]}
    first = _outcome(merged, problems=problems, values={RULESET: [{"x": 1}]})
    renames = {"old_name": RULESET}
    (line,) = _judge(merged, first, _outcome(merged, values={RULESET: [{"x": 1}]}))
    assert line.endswith("[value of ]")  # without the renames, nobody wrote the value
    (line,) = _judge(merged, first, _outcome(merged, values={RULESET: [{"x": 1}]}), renames=renames)
    assert "reports 1 problem(s)" in line and f"value of {OLD}, {NEW}" in line
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known")}})
    second = _outcome(merged, values={RULESET: [{"x": 1}]})
    assert _judge(merged, first, second, tables=tables, renames=renames) == []
    (line,) = _judge(merged, second, second, tables=tables, renames=renames)
    assert "listed in KNOWN_UPDATE_GAPS" in line


def test_gap_without_message_covers_every_report_of_the_ruleset() -> None:
    merged = _merged()
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known")}})
    problems = {RULESET: [_problem(0, "KeyError: 'x'"), _problem(1, "ValueError: y")]}
    assert _judge(merged, _outcome(merged, problems=problems), tables=tables) == []


def test_gap_fixed_too_early_is_a_finding() -> None:
    merged = _merged()
    tables = Tables(
        **{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known", fixed_in=NEW)}}
    )
    (line,) = _judge(merged, _outcome(merged, problems={RULESET: [_problem(0)]}), tables=tables)
    assert "reports 1 problem(s)" in line and f"value of {OLD}, {NEW}" in line


def test_gap_of_another_edition_does_not_apply() -> None:
    merged = _merged()
    gap = Gap("known", editions=frozenset({Edition.COMMUNITY.long}))
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: gap}})
    lines = _judge(merged, _outcome(merged, problems={RULESET: [_problem(0)]}), tables=tables)
    assert len(lines) == 1 and "reports 1 problem(s)" in lines[0]


def test_gap_the_update_handles_is_stale() -> None:
    merged = _merged()
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known")}})
    (line,) = _judge(merged, _outcome(merged), tables=tables)
    assert line.startswith(f"{RULESET} is listed in KNOWN_UPDATE_GAPS (known)")


def test_gap_only_the_second_update_reports_is_not_stale() -> None:
    merged = _merged()
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("known")}})
    second = _outcome(merged, problems={RULESET: [_problem(0)]})
    assert _judge(merged, _outcome(merged), second, tables=tables) == []


def test_report_of_the_second_update_only_is_a_finding() -> None:
    merged = _merged()
    (line,) = _judge(merged, _outcome(merged), _outcome(merged, problems={RULESET: [_problem(0)]}))
    assert "a second update of the updated rules reports what the first did not" in line


def test_value_changed_again_is_a_finding_and_keeps_a_gap_alive() -> None:
    merged = _merged()
    second = _outcome(merged, values={RULESET: [{"levels": (1, 2)}, {"levels": (9, 9)}]})
    (line,) = _judge(merged, _outcome(merged), second)
    assert "not idempotent" in line and "Rule nr: 1" in line
    tables = Tables(**{**EMPTY.__dict__, "known_update_gaps": {RULESET: Gap("rewrites")}})
    assert _judge(merged, _outcome(merged), second, tables=tables) == []


def test_expected_report_is_no_finding_and_goes_stale() -> None:
    merged = _merged()
    report = ExpectedReport(
        message="refused",
        ruleset=RULESET,
        applies_to=lambda value: isinstance(value, dict) and value.get("levels") == (1, 2),
        reason="werk 1",
    )
    tables = Tables(**{**EMPTY.__dict__, "known_update_reports": (report,)})
    assert _judge(merged, _outcome(merged, problems={RULESET: [_problem(0)]}), tables=tables) == []
    # The same report about a value the werk is not about is a finding, and
    # the entry, not observed, is stale.
    finding, stale = _judge(
        merged, _outcome(merged, problems={RULESET: [_problem(1)]}), tables=tables
    )
    assert "reports 1 problem(s)" in finding
    assert "'refused' is listed in KNOWN_UPDATE_REPORTS" in stale
    (line,) = _judge(merged, _outcome(merged), tables=tables)
    assert "'refused' is listed in KNOWN_UPDATE_REPORTS" in line


def test_unknown_ruleset_is_a_finding_unless_listed() -> None:
    merged = _merged()
    first = _outcome(merged, values={}, unknown={RULESET: 2})
    (line,) = _judge(merged, first, _outcome(merged, values={}))
    assert "left" in line and "unknown ruleset" in line
    tables = Tables(**{**EMPTY.__dict__, "removed_without_handling": {RULESET: Gap("moved")}})
    assert _judge(merged, first, _outcome(merged, values={}), tables=tables) == []
    (line,) = _judge(merged, _outcome(merged), tables=tables)
    assert "listed in REMOVED_WITHOUT_HANDLING" in line


def test_vanished_rules_are_a_finding() -> None:
    merged = _merged()
    (line,) = _judge(merged, _outcome(merged, values={}), _outcome(merged, values={}))
    assert line.startswith("2 of the 2 rules vanished") and RULESET in line


@pytest.mark.parametrize(
    "tables",
    [
        replace(EMPTY, removed_rulesets=(RULESET,)),
        replace(EMPTY, deprecated_ruleset_patterns=(re.compile("checkgroup_parameters:ex"),)),
    ],
    ids=["removed", "deprecated"],
)
def test_rules_the_update_deletes_on_purpose_have_not_vanished(tables: Tables) -> None:
    merged = _merged()
    empty = _outcome(merged, values={})
    assert _judge(merged, empty, empty, tables=tables) == []


def test_dropped_candidate_is_a_finding_unless_listed() -> None:
    merged = _merged(dropped={RULESET: [Drop("the form refuses it", frozenset({OLD}))]})
    (line,) = _judge(merged, _outcome(merged))
    assert "the base release's own definition rejects a value" in line
    gap = Gap("its bug", ticket="CMK-1", fixed_in=NEW)
    tables = Tables(**{**EMPTY.__dict__, "rejected_by_the_base_release": {RULESET: gap}})
    assert _judge(merged, _outcome(merged), tables=tables) == []
    (line,) = _judge(_merged(), _outcome(_merged()), tables=tables)
    assert "listed in REJECTED_BY_THE_BASE_RELEASE (CMK-1: its bug)" in line


def test_sentinel_unreported_by_a_stage_is_a_finding() -> None:
    merged = _merged()
    reported = {SENTINEL_RULESET: [Problem(SENTINEL_RULESET, 0, PRE_FLIGHT, "boom")]}
    (line,) = _judge(merged, _outcome(merged), sentinel_problems=reported)
    assert f"the {TRANSFORMATION}, {VALIDATION} did not report the sentinel rule" in line


def test_crashes_come_first() -> None:
    merged = _merged()
    first = _outcome(merged, problems={RULESET: [_problem(0)]}, crashes=["the pre-flight crashed"])
    second = _outcome(merged, crashes=["again"])
    lines = _judge(merged, first, second)
    assert lines[:2] == ["the pre-flight crashed", "on the second update: again"]
    assert len(lines) == 3


@pytest.mark.parametrize(
    "table",
    [KNOWN_UPDATE_GAPS, REMOVED_WITHOUT_HANDLING, REJECTED_BY_THE_BASE_RELEASE],
    ids=["KNOWN_UPDATE_GAPS", "REMOVED_WITHOUT_HANDLING", "REJECTED_BY_THE_BASE_RELEASE"],
)
def test_every_gap_entry_can_apply(table: Mapping[str, Gap]) -> None:
    for name, gap in table.items():
        assert gap.reason, name
        assert all(gap.messages), name
        assert any(gap.applies(edition, gap.since or OLD) for edition in gap.editions), name


def test_every_expected_report_can_apply() -> None:
    for report in KNOWN_UPDATE_REPORTS:
        assert report.message and report.reason and report.ruleset
        assert any(report.applies(edition, report.since or OLD) for edition in report.editions)
