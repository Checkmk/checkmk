#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.plugins.smb.server_side_calls.disk_smb import active_check_config
from cmk.server_side_calls.v1 import HostConfig, IPv4Config, Secret

HOST_CONFIG = HostConfig(
    name="hostname",
    ipv4_config=IPv4Config(address="0.0.0.1"),
    macros={"$HOSTNAME$": "hostname"},
)

DEFAULT_SERVICE_NAME = {"prefix": "auto", "name": "$SHARE$"}


def _params(
    standard_settings: Mapping[str, object], *endpoints: Mapping[str, object]
) -> Mapping[str, object]:
    return {"endpoints": list(endpoints), "standard_settings": standard_settings}


@pytest.mark.parametrize(
    "standard_settings,expected_args",
    [
        (
            {
                "levels": ("fixed", (85.0, 95.0)),
                "host": ("use_parent_host", ""),
            },
            [
                "foo",
                "-H",
                "0.0.0.1",
                "--levels",
                "85.0",
                "95.0",
            ],
        ),
        (
            {
                "levels": ("no_levels", None),
                "host": ("define_host", "test_host"),
                "auth": ("credentials", {"user": "user_1", "password": Secret(1)}),
                "ip_address": "100.100.10.1",
            },
            [
                "foo",
                "-H",
                "test_host",
                "-u",
                "user_1",
                "--password-id",
                Secret(1),
                "-a",
                "100.100.10.1",
            ],
        ),
        (
            {
                "levels": ("fixed", (85.0, 95.0)),
                "host": ("define_host", "host_str"),
                "port": 123,
                "workgroup": "_workgroup",
                "auth": ("credentials", {"user": "user_1", "password": Secret(1)}),
                "ip_address": "168.1.4.23",
            },
            [
                "foo",
                "-H",
                "host_str",
                "--levels",
                "85.0",
                "95.0",
                "-W",
                "_workgroup",
                "--port",
                "123",
                "-u",
                "user_1",
                "--password-id",
                Secret(1),
                "-a",
                "168.1.4.23",
            ],
        ),
    ],
)
def test_check_disk_smb_argument_parsing(
    standard_settings: Mapping[str, object], expected_args: Sequence[str]
) -> None:
    params = _params(standard_settings, {"service_name": DEFAULT_SERVICE_NAME, "share": "foo"})
    (command,) = active_check_config(params, HOST_CONFIG)
    assert command.command_arguments == expected_args


@pytest.mark.parametrize(
    "service_name,share,expected",
    [
        pytest.param(DEFAULT_SERVICE_NAME, "projects", "SMB Share projects", id="default"),
        pytest.param(DEFAULT_SERVICE_NAME, "C$", "SMB Share C", id="dollar removed from share"),
        pytest.param(
            {"prefix": "none", "name": "Backup on $HOSTNAME$"},
            "backup",
            "Backup on hostname",
            id="host macro without prefix",
        ),
        pytest.param(
            {"prefix": "auto", "name": "$SHARE$ ($HOSTNAME$)"},
            "data",
            "SMB Share data (hostname)",
            id="share and host macro",
        ),
    ],
)
def test_service_name_resolves_prefix_and_macros(
    service_name: Mapping[str, str], share: str, expected: str
) -> None:
    params = _params(
        {"levels": ("no_levels", None), "host": ("use_parent_host", "")},
        {"service_name": service_name, "share": share},
    )

    (command,) = active_check_config(params, HOST_CONFIG)

    assert command.service_description == expected


def test_individual_settings_override_standard_settings() -> None:
    params = _params(
        {
            "levels": ("fixed", (85.0, 95.0)),
            "host": ("use_parent_host", ""),
            "workgroup": "CORP",
            "auth": ("credentials", {"user": "monitoring", "password": Secret(1)}),
        },
        {"service_name": DEFAULT_SERVICE_NAME, "share": "projects"},
        {
            "service_name": DEFAULT_SERVICE_NAME,
            "share": "backup",
            "individual_settings": {
                "levels": ("fixed", (90.0, 98.0)),
                "auth": ("credentials", {"user": "backup", "password": Secret(2)}),
            },
        },
    )

    commands = [
        (command.service_description, command.command_arguments)
        for command in active_check_config(params, HOST_CONFIG)
    ]

    assert commands == [
        (
            "SMB Share projects",
            [
                "projects",
                "-H",
                "0.0.0.1",
                "--levels",
                "85.0",
                "95.0",
                "-W",
                "CORP",
                "-u",
                "monitoring",
                "--password-id",
                Secret(1),
            ],
        ),
        (
            "SMB Share backup",
            [
                "backup",
                "-H",
                "0.0.0.1",
                "--levels",
                "90.0",
                "98.0",
                "-W",
                "CORP",
                "-u",
                "backup",
                "--password-id",
                Secret(2),
            ],
        ),
    ]


def test_no_authentication_drops_standard_credentials() -> None:
    params = _params(
        {
            "levels": ("no_levels", None),
            "host": ("use_parent_host", ""),
            "auth": ("credentials", {"user": "monitoring", "password": Secret(1)}),
        },
        {
            "service_name": DEFAULT_SERVICE_NAME,
            "share": "public",
            "individual_settings": {"auth": ("none", None)},
        },
    )

    (command,) = active_check_config(params, HOST_CONFIG)

    assert command.command_arguments == ["public", "-H", "0.0.0.1"]
