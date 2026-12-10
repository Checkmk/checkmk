#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable

from pydantic import BaseModel

from cmk.server_side_calls.v1 import HostConfig, Secret, SpecialAgentCommand, SpecialAgentConfig


class Params(BaseModel, frozen=True):
    url: str
    verify_cert: bool
    username: str
    password: Secret


def commands_function(
    params: Params,
    host_config: HostConfig,  # noqa: ARG001
) -> Iterable[SpecialAgentCommand]:
    args: list[str | Secret] = ["--url", params.url]
    if not params.verify_cert:
        args.append("--disable-cert-verification")
    args += ["--username", params.username, "--password-id", params.password]
    yield SpecialAgentCommand(command_arguments=args)


special_agent_xenserver = SpecialAgentConfig(
    name="xenserver",
    parameter_parser=Params.model_validate,
    commands_function=commands_function,
)
