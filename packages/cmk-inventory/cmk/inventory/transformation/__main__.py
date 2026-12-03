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

from cmk.ccc.log import CMKFormatter
from cmk.inventory.host_names import collect_all_host_names, HostNamesCollector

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
        help="Specify the bundle length. Only applies without --all or --host-name.",
    )
    hosts = parser.add_mutually_exclusive_group()
    hosts.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="Transform all remaining inventory trees of known hosts",
    )
    hosts.add_argument(
        "--host-name",
        nargs="*",
        default=[],
        help="Transform inventory trees of host names",
    )
    return parser.parse_args(args=argv[1:])


def run(
    argv: Sequence[str],
    *,
    omd_root: Path,
    logger: logging.Logger,
    clock: Callable[[], float],
    collect_host_names: HostNamesCollector,
) -> int:
    args = _parse_arguments(argv)
    try:
        all_host_names = collect_host_names()
    except subprocess.CalledProcessError as e:
        logger.error("Failed to collect the host names: %(error)s", {"error": e})  # noqa: TRY400
        return 1
    if args.show_results:
        try:
            return show_transformation_results(
                omd_root=omd_root,
                all_host_names=all_host_names,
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
            filter_host_names=all_host_names if args.all else args.host_name,
            all_host_names=all_host_names,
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
        collect_host_names=collect_all_host_names,
    )


if __name__ == "__main__":
    sys.exit(main())
