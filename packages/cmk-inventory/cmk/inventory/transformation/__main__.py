#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import os
import subprocess
import sys
import time
from argparse import ArgumentParser, Namespace
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from cmk.ccc.log import CMKFormatter

from .tree_files import show_transformation_results, transform_inventory_trees

logger = logging.getLogger(__name__)


def _parse_arguments(argv: Sequence[str]) -> Namespace:
    parser = ArgumentParser(prog="cmk-transform-inventory-trees")
    parser.add_argument(
        "--debug",
        action="store_true",
        default=False,
        help="Catch Python exceptions",
    )
    parser.add_argument(
        "--show-results",
        action="store_true",
        default=False,
        help="Show results",
    )
    parser.add_argument(
        "--details",
        action="store_true",
        default=False,
        help="Show the result of every transformed tree. Only applies with --show-results.",
    )
    parser.add_argument(
        "--bundle-length",
        type=int,
        default=0,
        help="Specify the bundle length. Only applies if no host names are given.",
    )
    parser.add_argument(
        "--host-name",
        nargs="*",
        default=[],
        help="Transform inventory trees of host names",
    )
    return parser.parse_args(args=argv[1:])


def _collect_hosts() -> Sequence[str]:
    return list(
        set(
            subprocess.check_output(
                ["check_mk", "--list-hosts", "--all-sites", "--include-offline"],
                encoding="utf-8",
            ).splitlines()
        )
    )


class HostNamesCollector(Protocol):
    def __call__(self) -> Sequence[str]: ...


def run(
    argv: Sequence[str],
    *,
    omd_root: Path,
    logger: logging.Logger,
    clock: Callable[[], float],
    collect_host_names: HostNamesCollector = _collect_hosts,
) -> int:
    args = _parse_arguments(argv)
    if args.show_results:
        try:
            return show_transformation_results(
                omd_root=omd_root,
                all_host_names=collect_host_names(),
                show_details=args.details,
            )
        except Exception:
            logger.exception("Failed to show the inventory tree transformation results")
            return 1
    try:
        return transform_inventory_trees(
            logger=logger,
            omd_root=omd_root,
            bundle_length=args.bundle_length,
            filter_host_names=args.host_name,
            all_host_names=collect_host_names(),
            clock=clock,
        )
    except Exception:
        logger.exception("Failed to transform inventory trees")
        return 1


def main() -> int:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(CMKFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return run(
        sys.argv,
        omd_root=Path(os.environ.get("OMD_ROOT", "")),
        logger=logger,
        clock=time.perf_counter,
    )


if __name__ == "__main__":
    sys.exit(main())
