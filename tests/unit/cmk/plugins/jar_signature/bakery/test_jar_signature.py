#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from cmk.bakery.v2 import OS, Plugin, PluginConfig
from cmk.plugins.jar_signature.bakery.jar_signature import bakery_plugin_jar_signature
from tests.testlib.unit.bakelet_testing import APIBakeletTestSet, run_v2_bakelet_test

PLUGIN_NAME = "jar_signature"

CONFIG_LINES = [
    "JAVA_HOME=/home/oracle/bin/jdk_latest_version",
    "JAR_PATH='/home/oracle/fmw/11gR2/as_1/forms/java/*.jar /some/more/path'",
]

TEST_SETS: dict[str, APIBakeletTestSet] = {
    "deploy": APIBakeletTestSet(
        conf={
            "deployment": ("sync", None),
            "java_home": "/home/oracle/bin/jdk_latest_version",
            "paths": [
                "/home/oracle/fmw/11gR2/as_1/forms/java/*.jar",
                "/some/more/path",
            ],
        },
        files=[
            Plugin(base_os=OS.LINUX, source=Path("jar_signature")),
            PluginConfig(
                base_os=OS.LINUX,
                lines=CONFIG_LINES,
                target=Path("jar_signature.cfg"),
                include_header=True,
            ),
        ],
    ),
    "dont_deploy": APIBakeletTestSet(
        conf={"deployment": ("do_not_deploy", None)},
        files=[],
    ),
}


@pytest.mark.parametrize("test_name", TEST_SETS)
def test_jar_signature(
    test_name: str,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    run_v2_bakelet_test(bakery_plugin_jar_signature, TEST_SETS[test_name], mocker, tmp_path)
