#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Which checks the repo_checks aspect runs on which targets, and on what.

The fixtures are in BUILD; :reports runs the aspect on them and maps each
fixture to its SARIF report, which has a run per check. Only unused_dep has a
finding. :lint_reports does the same with the aspect that `bazel lint` runs.
"""

import json
import os
from pathlib import Path


def _runs(target: str, reports: str = "REPO_CHECKS_REPORTS") -> list[tuple[str, list[str]]] | None:
    """Each check in the target's report with the rule IDs of its findings.

    reports is the environment variable with the path of the reports' map.
    None if the target gets no report, an empty list for an empty report.
    """
    report = json.loads(Path(os.environ[reports]).read_text())[target]
    if report is None:
        return None
    text = Path(report).read_text()
    if not text:
        return []
    return [
        (run["tool"]["driver"]["name"], [result["ruleId"] for result in run["results"]])
        for run in json.loads(text)["runs"]
    ]


def test_a_py_library_gets_all_checks() -> None:
    runs = _runs("py_lib")

    assert runs == [("deballast", []), ("LicenseHeaderCheck", []), ("PythonExtensionCheck", [])]


def test_a_filegroup_tagged_python_gets_the_license_header_and_extension_checks() -> None:
    # fixture.txt has no license header, but only .py files get that check.
    runs = _runs("tagged_filegroup")

    assert runs == [("LicenseHeaderCheck", []), ("PythonExtensionCheck", [])]


def test_a_filegroup_with_source_files_gets_only_the_extension_check() -> None:
    # Without a tag, the other two checks don't take its files for Python.
    runs = _runs("plain_filegroup")

    assert runs == [("PythonExtensionCheck", [])]


def test_no_lint_leaves_only_the_extension_check() -> None:
    # Like its old separate aspect, the extension check ignores no-lint.
    runs = _runs("no_lint")

    assert runs == [("PythonExtensionCheck", [])]


def test_no_python_extension_checker_skips_only_the_extension_check() -> None:
    runs = _runs("no_extension_check")

    assert runs == [("deballast", []), ("LicenseHeaderCheck", [])]


def test_generated_srcs_get_only_the_deballast_check() -> None:
    # The other two checks only look at source files.
    runs = _runs("generated_srcs")

    assert runs == [("deballast", [])]


def test_a_target_without_source_files_gets_no_report() -> None:
    # Like npm's node_modules/<package>/dir filegroups, whose reports would lie
    # inside their package's directory.
    runs = _runs("generated_filegroup")

    assert runs is None


def test_an_unused_dep_is_reported() -> None:
    runs = _runs("unused_dep")

    assert runs == [
        ("deballast", ["unused-dep"]),
        ("LicenseHeaderCheck", []),
        ("PythonExtensionCheck", []),
    ]


def test_a_pytest_paths_helper_gets_no_checks() -> None:
    # The helper holds its py_test's srcs, which the test's own report covers.
    runs = _runs("fixture_test.pytest_paths")

    assert runs is None


def test_bazel_lint_skips_a_fixture_with_deliberate_findings() -> None:
    runs = _runs("unused_dep", reports="LINT_REPO_CHECKS_REPORTS")

    assert runs is None


def test_bazel_lint_checks_the_other_fixtures() -> None:
    runs = _runs("py_lib", reports="LINT_REPO_CHECKS_REPORTS")

    assert runs == [("deballast", []), ("LicenseHeaderCheck", []), ("PythonExtensionCheck", [])]
