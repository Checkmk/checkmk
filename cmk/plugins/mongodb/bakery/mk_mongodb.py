#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import configparser
import io
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import assert_never, Final, Literal

from pydantic import BaseModel

from cmk.bakery.v2 import BakeryPlugin, OS, Plugin, PluginConfig, Secret

_CertKeyChoices = Literal["cert_filepath", "uploaded_cert_file"]


class _TlsConfig(BaseModel):
    insecure: bool
    ca_file: str | None = None
    cert_key_file: tuple[_CertKeyChoices, str] | None = None


_AuthMechanism = Literal[
    "DEFAULT",
    "MONGODB_CR",
    "SCRAM_SHA_256",
    "SCRAM_SHA_1",
    "MONGODB_X509",
]

_PYMONGO_MECHANISM: Final[Mapping[_AuthMechanism, str]] = {
    "DEFAULT": "DEFAULT",
    "MONGODB_CR": "MONGODB-CR",
    "SCRAM_SHA_256": "SCRAM-SHA-256",
    "SCRAM_SHA_1": "SCRAM-SHA-1",
    "MONGODB_X509": "MONGODB-X509",
}
"""The rule set's names, which must be identifiers, to the names pymongo expects"""


class _AuthConfig(BaseModel):
    auth_mechanism: _AuthMechanism
    auth_source: str
    username: str
    password: Secret
    host: str | None = None
    port: int | None = None
    tls: _TlsConfig | None = None


class _Config(BaseModel):
    deployment: tuple[Literal["do_not_deploy", "sync", "cached"], float | None]
    auth: tuple[Literal["no_auth"], None] | tuple[Literal["auth"], _AuthConfig] = ("no_auth", None)


class MongoDBConfigParser(configparser.ConfigParser):
    def __init__(self) -> None:
        super().__init__()
        self["MONGODB"] = {}

    def get_lines(self) -> list[str]:
        buffer = io.StringIO()
        self.write(buffer)
        return buffer.getvalue().rstrip().split("\n")


def _verbatim(value: str) -> str:
    """The value escaped, as the agent plug-in reads mk_mongodb.cfg with interpolation"""
    return value.replace("%", "%%")


def _update_parser_with_cert(
    parser: MongoDBConfigParser, opt_name: _CertKeyChoices, value: str
) -> Iterable[PluginConfig]:
    match opt_name:
        case "cert_filepath":
            parser["MONGODB"]["tls_cert_key_file"] = _verbatim(value)
        case "uploaded_cert_file":
            parser["MONGODB"]["tls_cert_key_file"] = "/etc/check_mk/mk_mongodb.pem"
            yield PluginConfig(
                base_os=OS.LINUX,
                lines=[value],
                target=Path("mk_mongodb.pem"),
            )
        case _:
            assert_never(opt_name)


def get_mk_mongodb_files(conf: _Config) -> Iterable[Plugin | PluginConfig]:
    if conf.deployment[0] == "do_not_deploy":
        return

    interval = conf.deployment[1]
    yield Plugin(base_os=OS.LINUX, source=Path("mk_mongodb.py"), interval=interval)

    auth = conf.auth[1] if conf.auth[0] == "auth" else None
    parser = make_config_parser(auth)

    if auth is not None and auth.tls is not None and (ckf := auth.tls.cert_key_file) is not None:
        yield from _update_parser_with_cert(parser, *ckf)

    yield PluginConfig(
        base_os=OS.LINUX,
        lines=parser.get_lines(),
        target=Path("mk_mongodb.cfg"),
        include_header=True,
    )


def make_config_parser(auth: _AuthConfig | None) -> MongoDBConfigParser:
    parser = MongoDBConfigParser()
    if auth is None:
        return parser

    parser["MONGODB"] = {
        "username": _verbatim(auth.username),
        "password": _verbatim(auth.password.revealed),
        "auth_source": _verbatim(auth.auth_source),
        "auth_mechanism": _PYMONGO_MECHANISM[auth.auth_mechanism],
    }
    if auth.host is not None:
        parser["MONGODB"]["host"] = _verbatim(auth.host)
    if auth.port is not None:
        parser["MONGODB"]["port"] = str(auth.port)

    if auth.tls is not None:
        parser["MONGODB"].update(
            {
                "tls_enable": "true",
                "tls_verify": str(not auth.tls.insecure).lower(),
            }
        )
        if auth.tls.ca_file:
            parser["MONGODB"]["tls_ca_file"] = _verbatim(auth.tls.ca_file)

    return parser


bakery_plugin_mk_mongodb = BakeryPlugin(
    name="mk_mongodb",
    parameter_parser=_Config.model_validate,
    default_parameters=None,
    files_function=get_mk_mongodb_files,
)
