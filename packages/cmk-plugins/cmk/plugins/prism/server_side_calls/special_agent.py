#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator, Mapping

from cmk.plugins.prism.v4_sections import V4_SECTIONS
from cmk.server_side_calls.v1 import (
    HostConfig,
    noop_parser,
    Secret,
    SpecialAgentCommand,
    SpecialAgentConfig,
)


def _prism_arguments(
    params: Mapping[str, object],
    host_config: HostConfig,
) -> list[str | Secret]:
    assert isinstance(secret := params["password"], Secret)

    args: list[str | Secret] = [
        "--server",
        host_config.primary_ip_config.address,
        "--hostname",
        host_config.name,
        "--username",
        str(params["username"]),
        "--password-id",
        secret,
    ]

    if "port" in params:
        args.extend(["--port", str(params["port"])])

    if params["no_cert_check"]:
        args.append("--no-cert-check")
    else:
        args.extend(["--cert-server-name", host_config.name])

    if "timeout" in params:
        args.extend(["--timeout", f"{params['timeout']:.0f}"])

    return args


def generate_prism_command(
    params: Mapping[str, object],
    host_config: HostConfig,
) -> Iterator[SpecialAgentCommand]:
    yield SpecialAgentCommand(command_arguments=_prism_arguments(params, host_config))


def generate_prism_v4_command(
    params: Mapping[str, object],
    host_config: HostConfig,
) -> Iterator[SpecialAgentCommand]:
    yield SpecialAgentCommand(
        command_arguments=[
            *_prism_arguments(params, host_config),
            "--sections",
            ",".join(V4_SECTIONS),
        ]
    )


special_agent_prism = SpecialAgentConfig(
    name="prism",
    parameter_parser=noop_parser,
    commands_function=generate_prism_command,
)

special_agent_prism_v4 = SpecialAgentConfig(
    name="prism_v4",
    parameter_parser=noop_parser,
    commands_function=generate_prism_v4_command,
)
