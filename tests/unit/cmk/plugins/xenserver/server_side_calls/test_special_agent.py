#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.plugins.xenserver.server_side_calls.special_agent import commands_function, Params
from cmk.server_side_calls.v1 import HostConfig, IPv4Config, Secret, SpecialAgentCommand


@pytest.mark.parametrize(
    ["params", "expected_args"],
    [
        pytest.param(
            {
                "url": "https://xen.example.com",
                "verify_cert": True,
                "username": "monitor",
                "password": Secret(1),
            },
            [
                "--url",
                "https://xen.example.com",
                "--username",
                "monitor",
                "--password-id",
                Secret(1),
            ],
            id="verify certificate",
        ),
        pytest.param(
            {
                "url": "https://xen.example.com",
                "verify_cert": False,
                "username": "monitor",
                "password": Secret(1),
            },
            [
                "--url",
                "https://xen.example.com",
                "--disable-cert-verification",
                "--username",
                "monitor",
                "--password-id",
                Secret(1),
            ],
            id="no certificate verification",
        ),
    ],
)
def test_commands_function(
    params: Mapping[str, object], expected_args: Sequence[str | Secret]
) -> None:
    assert list(
        commands_function(
            Params.model_validate(params),
            HostConfig(name="xenpool", ipv4_config=IPv4Config(address="1.2.3.4")),
        )
    ) == [SpecialAgentCommand(command_arguments=expected_args)]
