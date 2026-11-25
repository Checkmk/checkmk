#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Command line shared by the legacy and the v4 Prism agent"""

import argparse
from collections.abc import Sequence

from cmk.password_store.v1 import parser_add_secret_option, resolve_secret_option
from cmk.server_side_programs.v1 import vcrtrace

PASSWORD_OPTION = "password"


def parse_arguments(argv: Sequence[str] | None, doc: str) -> argparse.Namespace:
    return new_parser(doc).parse_args(argv)


def new_parser(doc: str) -> argparse.ArgumentParser:
    prog, description = doc.split("\n\n", maxsplit=1)
    parser = argparse.ArgumentParser(
        prog=prog, description=description, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--debug",
        "-d",
        action="store_true",
        help="Enable debug mode (keep some exceptions unhandled)",
    )
    parser.add_argument("--verbose", "-v", action="count", default=0)
    parser.add_argument(
        "--vcrtrace",
        "--tracefile",
        default=False,
        action=vcrtrace(
            # This is the result of a refactoring.
            # I did not check if it makes sense for this special agent.
            filter_headers=[("authorization", "****"), ("cookie", "****")],
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=10,
        help="Timeout in seconds for network connects (default=10)",
    )
    parser.add_argument(
        "--server", type=str, required=True, metavar="ADDRESS", help="host to connect to"
    )
    parser.add_argument("--port", type=int, metavar="PORT", default=9440)
    parser.add_argument(
        "--hostname",
        metavar="HOST",
        help="Checkmk host this agent runs for, to keep its state apart (default=--server)",
    )
    parser.add_argument(
        "--username", type=str, required=True, metavar="USER", help="user account on prism"
    )
    parser_add_secret_option(
        parser, long=f"--{PASSWORD_OPTION}", required=True, help="password for that account"
    )
    cert_args = parser.add_mutually_exclusive_group()
    cert_args.add_argument(
        "--no-cert-check", action="store_true", help="Do not verify TLS certificate"
    )
    cert_args.add_argument(
        "--cert-server-name",
        help="Expect this as the servers name in the ssl certificate. Overrides '--no-cert-check'.",
    )

    return parser


def password(args: argparse.Namespace) -> str:
    return resolve_secret_option(args, PASSWORD_OPTION).reveal()


def cert_check(args: argparse.Namespace) -> bool | str:
    return args.cert_server_name or not args.no_cert_check
