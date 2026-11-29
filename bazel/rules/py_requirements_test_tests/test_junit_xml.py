#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
from pathlib import Path
from xml.etree import ElementTree


def test_the_runner_reports_each_check_to_bazel(tmp_path: Path) -> None:
    xml_file = tmp_path / "test.xml"

    # As bazel test runs it, with the args of the macro and the XML file, while the launcher sets
    # the target. A --test_filter of this test must not select the probe's checks.
    env = {k: v for k, v in os.environ.items() if k != "TESTBRIDGE_TEST_ONLY"}
    subprocess.run(
        [
            os.environ["PROBE"],
            "--config-file=/dev/null",
            "--rootdir=.",
            "--confcutdir=.",
            "-p",
            "no:cacheprovider",
        ],
        env={**env, "XML_OUTPUT_FILE": str(xml_file)},
        check=True,
    )

    suite = ElementTree.parse(xml_file).getroot().find("testsuite")
    assert suite is not None
    assert suite.get("name") == "//bazel/rules/py_requirements_test_tests:probe"
    assert sorted(case.get("name", "") for case in suite.findall("testcase")) == [
        "test_dev_dependencies_are_declared",
        "test_known_undeclared_entries_still_apply",
        "test_known_unused_entries_still_apply",
        "test_runtime_dependencies_are_declared",
        "test_runtime_dependencies_are_used",
    ]
