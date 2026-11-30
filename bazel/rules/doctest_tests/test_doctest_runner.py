#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import re
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import pytest

FAILING = "bazel.rules.doctest_tests.failing_lib"
BROKEN = "bazel.rules.doctest_tests.broken_lib"
SKIPPING = "bazel.rules.doctest_tests.skipping_lib"


def _run(runner: str, xml_file: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    # As bazel test runs it, with the XML file and the target. The test filter of this test
    # must not reach the runner.
    outer = {k: v for k, v in os.environ.items() if k != "TESTBRIDGE_TEST_ONLY"}
    return subprocess.run(
        [os.environ[runner], *args],
        env={**outer, "XML_OUTPUT_FILE": str(xml_file), "TEST_TARGET": "//probe:target", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _suite(xml_file: Path) -> ElementTree.Element:
    suite = ElementTree.parse(xml_file).getroot().find("testsuite")
    assert suite is not None
    assert suite.get("name") == "//probe:target"
    return suite


def _names(xml_file: Path) -> list[str]:
    return sorted(case.get("name", "") for case in _suite(xml_file).findall("testcase"))


def _outcome(xml_file: Path, name: str) -> ElementTree.Element:
    cases = {case.get("name"): case for case in _suite(xml_file).findall("testcase")}
    [outcome] = list(cases[name])
    return outcome


def test_the_runner_reports_each_doctest_named_as_pytest_names_it(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("PROBE", xml_file).returncode == 0

    assert sorted(
        (case.get("classname", ""), case.get("name", ""))
        for case in _suite(xml_file).findall("testcase")
    ) == [
        ("bazel.rules.doctest_tests.probe_lib", "probe_lib"),
        ("bazel.rules.doctest_tests.probe_lib", "probe_lib.double"),
        ("bazel.rules.doctest_tests.probe_lib", "probe_lib.halve"),
        ("bazel.rules.doctest_tests.probe_lib", "probe_lib.old_halve"),
    ]


def test_a_failing_doctest_is_a_failure_that_names_the_example(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.wrong").returncode == 1

    failure = _outcome(xml_file, f"{FAILING}.wrong")
    assert (failure.tag, failure.get("message")) == (
        "failure",
        "AssertionError: Failed example: 2 * 2",
    )
    assert "Expected:\n    5\nGot:\n    4" in (failure.text or "")


def test_a_raising_doctest_is_an_error_that_names_the_exception(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising").returncode == 1

    error = _outcome(xml_file, f"{FAILING}.raising")
    assert (error.tag, error.get("message")) == ("error", "ValueError: no value")


def test_an_exception_is_named_with_its_module(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising_from_a_module")

    assert _outcome(xml_file, f"{FAILING}.raising_from_a_module").get("message") == (
        "json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)"
    )


def test_an_exception_that_cannot_be_shown_is_named(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising_an_unprintable")

    assert _outcome(xml_file, f"{FAILING}.raising_an_unprintable").get("message") == (
        f"{FAILING}.Unprintable: <exception str() failed>"
    )


def test_a_message_starts_with_its_first_line_of_text(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising_a_blank_line")

    assert _outcome(xml_file, f"{FAILING}.raising_a_blank_line").get("message") == (
        "ValueError: on the second line"
    )


def test_a_syntax_error_is_named_as_such(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.invalid")

    assert re.fullmatch(
        rf"SyntaxError: .+ \(<doctest {FAILING}\.invalid\[0\]>, line 1\)",
        _outcome(xml_file, f"{FAILING}.invalid").get("message", ""),
    )


@pytest.mark.parametrize("doctest", ["raising_then_wrong", "wrong_then_raising"])
def test_an_error_outweighs_a_failure_of_the_same_doctest(tmp_path: Path, doctest: str) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.{doctest}")

    assert _outcome(xml_file, f"{FAILING}.{doctest}").tag == "error"


def test_the_first_of_two_errors_names_the_cause(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising_twice")

    assert _outcome(xml_file, f"{FAILING}.raising_twice").get("message") == "ValueError: first"


def test_a_doctest_with_a_skipped_example_passes(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert (
        _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.partly_skipped").returncode == 0
    )

    cases = {case.get("name"): case for case in _suite(xml_file).findall("testcase")}
    assert list(cases[f"{FAILING}.partly_skipped"]) == []


def test_a_doctest_with_only_skipped_examples_is_skipped(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.skipped").returncode == 0

    assert _outcome(xml_file, f"{FAILING}.skipped").tag == "skipped"


def test_the_suite_counts_each_outcome(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file)

    suite = _suite(xml_file)
    assert (
        suite.get("tests"),
        suite.get("failures"),
        suite.get("errors"),
        suite.get("skipped"),
    ) == (
        "13",
        "2",
        "9",
        "1",
    )


def test_output_that_xml_forbids_is_escaped(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.colored")

    assert "Got:\n    \\x1b[31mred\\x1b[0m" in (_outcome(xml_file, f"{FAILING}.colored").text or "")


def test_a_message_that_xml_forbids_is_escaped(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("FAILING", xml_file, TESTBRIDGE_TEST_ONLY=f"{FAILING}.raising_an_escape")

    message = _outcome(xml_file, f"{FAILING}.raising_an_escape").get("message")
    assert message == "ValueError: an \\x1b escape"


def test_a_module_that_fails_to_import_is_an_error_named_after_it(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("UNCOLLECTABLE", xml_file, TESTBRIDGE_TEST_ONLY=BROKEN).returncode == 1

    error = _outcome(xml_file, BROKEN)
    assert (error.tag, error.get("message")) == ("error", "RuntimeError: broken on import")


def test_a_module_that_skips_itself_on_import_is_skipped(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("UNCOLLECTABLE", xml_file, TESTBRIDGE_TEST_ONLY=SKIPPING).returncode == 0

    skip = _outcome(xml_file, SKIPPING)
    assert (skip.tag, skip.get("message")) == ("skipped", "not on this system")


def test_one_module_that_fails_to_import_stops_no_other(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    _run("UNCOLLECTABLE", xml_file)

    assert _names(xml_file) == [BROKEN, SKIPPING]


def test_a_test_filter_selects_the_doctests_whose_names_contain_it(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("PROBE", xml_file, TESTBRIDGE_TEST_ONLY="halve").returncode == 0

    assert _names(xml_file) == ["probe_lib.halve", "probe_lib.old_halve"]


def test_a_test_filter_with_a_wildcard_matches_whole_names(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("PROBE", xml_file, TESTBRIDGE_TEST_ONLY="*probe_lib").returncode == 0

    assert _names(xml_file) == ["probe_lib"]


def test_a_test_filter_that_selects_nothing_fails(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    run = _run("PROBE", xml_file, TESTBRIDGE_TEST_ONLY="hlave")

    assert (run.returncode, xml_file.exists()) == (5, False)


def test_the_runner_shows_deprecation_warnings(tmp_path: Path) -> None:
    run = _run("PROBE", tmp_path / "test.xml", TESTBRIDGE_TEST_ONLY="old_halve")

    assert "DeprecationWarning: use halve" in run.stderr


def test_the_runner_takes_unittest_arguments(tmp_path: Path) -> None:
    run = _run("PROBE", tmp_path / "test.xml", "-v", TESTBRIDGE_TEST_ONLY="double")

    assert "Doctest: probe_lib.double ... ok" in run.stderr


def test_a_module_is_skipped_when_optimization_drops_its_docstrings(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    # -OO drops the docstrings, and with them the doctests.
    assert _run("PROBE", xml_file, PYTHONOPTIMIZE="2").returncode == 0

    assert _outcome(xml_file, "probe_lib").tag == "skipped"


def test_a_target_without_doctests_passes(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    assert _run("EMPTY", xml_file).returncode == 0

    assert _suite(xml_file).get("tests") == "0"
