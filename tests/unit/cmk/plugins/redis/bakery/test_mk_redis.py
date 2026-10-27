#!/usr/bin/env python3
# Copyright (C) 2021 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from pathlib import Path

import pytest
from pytest_mock import MockerFixture

from cmk.bakery.v2 import OS, Plugin, PluginConfig, Secret
from cmk.ccc.exceptions import MKGeneralException
from cmk.plugins.redis.bakery.mk_redis import bakery_plugin_mk_redis
from tests.testlib.unit.bakelet_testing import APIBakeletTestSet, run_v2_bakelet_test

PLUGIN_NAME = "mk_redis"

TEST_SETS: dict[str, APIBakeletTestSet] = {
    "auto": APIBakeletTestSet(
        conf={"deployment": ("sync", None), "instances": ("autodetect", None)},
        files=[
            Plugin(
                base_os=OS.LINUX,
                source=Path("mk_redis"),
            ),
            PluginConfig(
                base_os=OS.LINUX,
                lines=[
                    "# Autodetect instances",
                ],
                target=Path("mk_redis.cfg"),
                include_header=True,
            ),
        ],
    ),
    "do_not_deploy": APIBakeletTestSet(
        conf={"deployment": ("do_not_deploy", None)},
        files=[],
    ),
    "static": APIBakeletTestSet(
        conf={
            "deployment": ("sync", None),
            "instances": (
                "static",
                [
                    {
                        "instance": "inst1",
                        "connection": (
                            "tcp",
                            {
                                "host": "localhost",
                                "port": 123,
                            },
                        ),
                        "password": ("no_password", None),
                    },
                    {
                        "instance": "inst2",
                        "connection": (
                            "tcp",
                            {
                                "host": "localhost",
                                "port": 123,
                            },
                        ),
                        "password": (
                            "password",
                            Secret("pw1@%$123", "explicit_password", "uuid-1"),
                        ),
                    },
                    {
                        "instance": "inst3",
                        "connection": ("unix_socket", {"socket": "/path/to/socket"}),
                        "password": ("no_password", None),
                    },
                    {
                        "instance": "inst-4",
                        "connection": (
                            "tcp",
                            {
                                "host": "localhost",
                                "port": 123,
                            },
                        ),
                        "password": ("no_password", None),
                    },
                ],
            ),
        },
        files=[
            Plugin(base_os=OS.LINUX, source=Path("mk_redis")),
            PluginConfig(
                base_os=OS.LINUX,
                lines=[
                    "REDIS_HOST_inst1=localhost",
                    "REDIS_PORT_inst1=123",
                    "REDIS_HOST_inst2=localhost",
                    "REDIS_PORT_inst2=123",
                    "REDIS_PASSWORD_inst2='pw1@%$123'",
                    "REDIS_HOST_inst3=/path/to/socket",
                    "REDIS_PORT_inst3=unix-socket",
                    "REDIS_HOST_inst_4=localhost",
                    "REDIS_PORT_inst_4=123",
                    "REDIS_INSTANCES=(inst1 inst2 inst3 inst-4)",
                ],
                target=Path("mk_redis.cfg"),
                include_header=True,
            ),
        ],
    ),
}


@pytest.mark.parametrize("test_name", TEST_SETS)
def test_mk_redis(
    test_name: str,
    mocker: MockerFixture,
    tmp_path: Path,
) -> None:
    run_v2_bakelet_test(bakery_plugin_mk_redis, TEST_SETS[test_name], mocker, tmp_path)


def test_mk_redis_rejects_instance_names_that_share_a_variable_name() -> None:
    conf = {
        "deployment": ("sync", None),
        "instances": (
            "static",
            [
                {
                    "instance": instance,
                    "connection": ("tcp", {"host": "localhost", "port": 123}),
                    "password": ("no_password", None),
                }
                for instance in ("cache-a", "cache_a")
            ],
        ),
    }

    with pytest.raises(MKGeneralException, match="cache-a"):
        list(bakery_plugin_mk_redis.files_function(bakery_plugin_mk_redis.parameter_parser(conf)))
