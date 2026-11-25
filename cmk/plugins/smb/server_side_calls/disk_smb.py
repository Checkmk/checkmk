#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Iterator, Sequence
from typing import Literal

from pydantic import BaseModel

from cmk.plugins.smb.lib.disk_smb_service_name import service_name
from cmk.server_side_calls.v1 import (
    ActiveCheckCommand,
    ActiveCheckConfig,
    HostConfig,
    replace_macros,
    Secret,
)

Host = tuple[Literal["use_parent_host", "define_host"], str]
Levels = tuple[Literal["no_levels"], None] | tuple[Literal["fixed"], tuple[float, float]]


class Auth(BaseModel):
    user: str
    password: Secret


class _CommonSettings(BaseModel):
    ip_address: str | None = None
    port: int | None = None
    workgroup: str | None = None
    auth: tuple[Literal["credentials"], Auth] | tuple[Literal["none"], None] | None = None


class Settings(_CommonSettings):
    host: Host | None = None
    levels: Levels | None = None


class StandardSettings(_CommonSettings):
    host: Host
    levels: Levels


class ServiceName(BaseModel):
    prefix: Literal["auto", "none"]
    name: str


class Endpoint(BaseModel):
    service_name: ServiceName
    share: str
    individual_settings: Settings | None = None


class Params(BaseModel):
    endpoints: Sequence[Endpoint]
    standard_settings: StandardSettings


def _merge_settings(standard: StandardSettings, individual: Settings | None) -> StandardSettings:
    if individual is None:
        return standard
    return standard.model_copy(
        update={field: getattr(individual, field) for field in individual.model_fields_set}
    )


def _get_address(host_config: HostConfig, host: Host) -> str:
    match host:
        case ("use_parent_host", _unused):
            return host_config.primary_ip_config.address
        case ("define_host", str(name)):
            return replace_macros(name, host_config.macros)
        case other:
            raise ValueError(other)


def _command_arguments(
    share: str, settings: StandardSettings, host_config: HostConfig
) -> Iterator[str | Secret]:
    yield replace_macros(share, host_config.macros)
    yield "-H"
    yield _get_address(host_config, settings.host)

    match settings.levels:
        case ("no_levels", None):
            pass
        case ("fixed", (warn, crit)):
            yield from ("--levels", str(warn), str(crit))

    if settings.workgroup is not None:
        yield from ("-W", replace_macros(settings.workgroup, host_config.macros))

    if settings.port is not None:
        yield from ("--port", str(settings.port))

    match settings.auth:
        case ("credentials", Auth(user=user, password=password)):
            yield from ("-u", user, "--password-id", password)
        case ("none", _) | None:
            pass

    if settings.ip_address is not None:
        yield from ("-a", replace_macros(settings.ip_address, host_config.macros))


def commands_check_disk_smb(
    params: Params, host_config: HostConfig
) -> Iterator[ActiveCheckCommand]:
    for endpoint in params.endpoints:
        settings = _merge_settings(params.standard_settings, endpoint.individual_settings)
        yield ActiveCheckCommand(
            service_description=replace_macros(
                service_name(
                    endpoint.service_name.prefix, endpoint.service_name.name, endpoint.share
                ),
                host_config.macros,
            ),
            command_arguments=list(_command_arguments(endpoint.share, settings, host_config)),
        )


active_check_config = ActiveCheckConfig(
    name="disk_smb",
    parameter_parser=Params.model_validate,
    commands_function=commands_check_disk_smb,
)
