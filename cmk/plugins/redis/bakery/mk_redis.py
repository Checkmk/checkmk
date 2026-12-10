#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from shlex import quote
from typing import Literal

from pydantic import BaseModel

from cmk.bakery.v2 import BakeError, BakeryPlugin, FileGenerator, OS, Plugin, PluginConfig, Secret


class _Tcp(BaseModel):
    host: str
    port: int


class _UnixSocket(BaseModel):
    socket: str


class _Instance(BaseModel):
    instance: str
    connection: tuple[Literal["tcp"], _Tcp] | tuple[Literal["unix_socket"], _UnixSocket]
    password: tuple[Literal["no_password"], None] | tuple[Literal["password"], Secret]


class _Config(BaseModel):
    deployment: tuple[Literal["do_not_deploy", "sync"], None]
    instances: (
        tuple[Literal["autodetect"], None] | tuple[Literal["static"], Sequence[_Instance]]
    ) = (
        "autodetect",
        None,
    )


def get_mk_redis_files(config: _Config) -> FileGenerator:
    if config.deployment[0] == "do_not_deploy":
        return

    yield Plugin(
        base_os=OS.LINUX,
        source=Path("mk_redis"),
    )

    yield PluginConfig(
        base_os=OS.LINUX,
        lines=list(_get_mk_redis_config(config)),
        target=Path("mk_redis.cfg"),
        include_header=True,
    )


def _variable_suffix(instance: str) -> str:
    """The agent plug-in derives the same suffix when it looks the values up.

    Both replace invalid bytes, so a multi-byte character becomes one
    underscore per byte.

    >>> _variable_suffix("My-Fourth-Redis")
    'My_Fourth_Redis'
    >>> _variable_suffix("cache-é")
    'cache___'
    """
    return re.sub(rb"[^A-Za-z0-9_]", b"_", instance.encode()).decode()


def _check_distinct_suffixes(instances: Iterable[str]) -> None:
    seen: dict[str, str] = {}
    for instance in instances:
        suffix = _variable_suffix(instance)
        if suffix in seen:
            # The message names the two instances. A variable keeps xgettext from extracting it.
            message = (
                f'The Redis instances "{seen[suffix]}" and "{instance}" cannot be told '
                "apart in the agent configuration, where every character that is invalid "
                'in a variable name becomes "_". Please rename one of them.'
            )
            raise BakeError(message)  # astrein: disable=localization
        seen[suffix] = instance


def _host_and_port(redis_instance: _Instance) -> tuple[str, str | int]:
    match redis_instance.connection:
        case ("tcp", tcp):
            return tcp.host, tcp.port
        case ("unix_socket", unix_socket):
            return unix_socket.socket, "unix-socket"


def _get_mk_redis_config(config: _Config) -> Iterator[str]:
    match config.instances:
        case ("autodetect", _):
            yield "# Autodetect instances"
        case ("static", instances):
            yield from _get_static_instances_config(instances)


def _get_static_instances_config(instances: Sequence[_Instance]) -> Iterator[str]:
    _check_distinct_suffixes(i.instance for i in instances)

    for redis_instance in instances:
        suffix = _variable_suffix(redis_instance.instance)
        host, port = _host_and_port(redis_instance)

        yield f"REDIS_HOST_{suffix}={quote(host)}"
        yield f"REDIS_PORT_{suffix}={quote(str(port))}"
        match redis_instance.password:
            case ("no_password", _):
                pass
            case ("password", password):
                yield f"REDIS_PASSWORD_{suffix}={quote(password.revealed)}"

    yield "REDIS_INSTANCES=(%s)" % " ".join(quote(i.instance) for i in instances)


bakery_plugin_mk_redis = BakeryPlugin(
    name="mk_redis",
    parameter_parser=_Config.model_validate,
    default_parameters=None,
    files_function=get_mk_redis_files,
)
