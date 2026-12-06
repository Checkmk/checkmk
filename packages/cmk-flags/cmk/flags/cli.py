#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""``cmk-flags``: query the feature flags of the site from shell scripts.

Init scripts use it instead of parsing ``feature_flags.json`` themselves, so that
the parsing stays in :mod:`cmk.flags.config`::

    if cmk-flags enabled exp_new_thing; then
        ...
    fi

Any flag of ``FlagConfig`` can be queried, derived flags included.

Exit codes of ``enabled``: 0 if the flag is on, 1 if it is off, 2 on any error
(a flag that is not declared, ``OMD_ROOT`` unset or empty, wrong usage), with a
message on stderr. Test for 0, not for "not 1", so that an error counts as off.
"""

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import fields
from pathlib import Path

from cmk.flags.config import FlagConfig, read, site_config_file

__all__ = ["main"]

_ON = 0
_OFF = 1
_ERROR = 2


def _parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="cmk-flags", description="Query the feature flags of this site."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    enabled = commands.add_parser(
        "enabled", help="Exit with 0 if the flag is on, 1 if it is off, 2 on an error."
    )
    enabled.add_argument("flag")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None, *, read_flags: Callable[[Path], FlagConfig] = read
) -> int:
    args = _parse_arguments(sys.argv[1:] if argv is None else argv)
    if not (omd_root := os.environ.get("OMD_ROOT")):
        sys.stderr.write("cmk-flags: OMD_ROOT is not set, run this in a site.\n")
        return _ERROR
    flags = read_flags(site_config_file(Path(omd_root)))
    # Derived flags too: a feature's flag may be the negation of its fallback flag.
    if args.flag not in {f.name for f in fields(flags)}:
        sys.stderr.write(f"cmk-flags: no feature flag is called {args.flag!r}.\n")
        return _ERROR
    return _ON if getattr(flags, args.flag) else _OFF
