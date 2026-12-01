#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Make the rule value dataset of this checkout's version, for one edition. See README.md.

Enumerates the values of every registered ruleset of the edition
(tests/testlib/integration/value_enumeration.py, with its leaf variants:
macros, empty and non-ASCII strings, IPv6, paths, out of range numbers, each
as far as the release's own validator takes it) in the same stand-in for a
site the test runs in, with the plug-ins of this checkout, and writes the
dataset. Run from a
checkout of the release, the edition chosen by the flag:

    bazel run --cmk_edition=pro //tests/integration/update_rule_values/dataset:generate -- \\
        --output /tmp/rule-values

make_datasets.sh runs it for every edition. The run is unattended: it writes
the dataset and prints its sha256, the pins.bzl entry, the use_repo name and
the upload command, or it exits non-zero naming what the enumeration could
not handle. That is a defect of the enumeration, which test_generation.py
finds on master first; nothing in the result is tweaked by hand.
"""

import argparse
import hashlib
import logging
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from cmk.ccc import version as cmk_version
from cmk.ccc.version import Edition
from tests.integration.update_rule_values.common import dataset
from tests.testlib.integration import site_stand_in

logger = logging.getLogger("make_dataset")

ALL_EDITIONS: Final = ("community", "pro", "ultimate", "ultimatemt", "cloud")

_NO_CHECK_PLUGIN: Final = (
    "no check plug-in is bound to the group, the enforced service form offers no check type"
)
_SITE_DATA: Final = "the form offers only what the site has configured, the stand-in has none"

NO_VALUES: Final[Mapping[str, str]] = {
    "cmc_influxdb_service_metrics": f"{_SITE_DATA}: InfluxDB connections",
    "custom_service_attributes": f"{_SITE_DATA}: custom service attributes",
    "host_icons_and_actions": f"{_SITE_DATA}: user icons and actions",
    "service_icons_and_actions": f"{_SITE_DATA}: user icons and actions",
    "telemetry_custom_service": f"{_SITE_DATA}: a metric backend connection for the query",
    "static_checks:azure_databases": _NO_CHECK_PLUGIN,
    "static_checks:azure_storageaccounts": _NO_CHECK_PLUGIN,
    "static_checks:ceph_status": _NO_CHECK_PLUGIN,
    "static_checks:checkmk_agent_plugins": _NO_CHECK_PLUGIN,
    "static_checks:cpu_utilization_cluster": _NO_CHECK_PLUGIN,
    "static_checks:esx_vsphere_objects": _NO_CHECK_PLUGIN,
    "static_checks:mailqueue_length": _NO_CHECK_PLUGIN,
    "static_checks:mem_cluster": _NO_CHECK_PLUGIN,
    "static_checks:mssql_blocked_sessions": _NO_CHECK_PLUGIN,
    "static_checks:omd_status": _NO_CHECK_PLUGIN,
    "static_checks:postgres_sessions": _NO_CHECK_PLUGIN,
    "static_checks:prism_container": _NO_CHECK_PLUGIN,
    "static_checks:ruckus_mac": _NO_CHECK_PLUGIN,
    "static_checks:sap_hana_proc": _NO_CHECK_PLUGIN,
    "static_checks:systemd_services": _NO_CHECK_PLUGIN,
    "static_checks:temperature_auto": _NO_CHECK_PLUGIN,
    "static_checks:temperature_trends": _NO_CHECK_PLUGIN,
}
"""Rulesets the enumeration finds no value of on purpose, with the reason. Any
other ruleset without a value fails the run (test_generation.py cannot find
it: without leaf variants hundreds of rulesets are empty), and so does an
entry whose ruleset has values again."""


class EnumerationDefects(Exception):
    """The enumeration could not handle something: no dataset from this run"""


def enumerate_rulesets(
    edition: Edition,
) -> tuple[Mapping[str, Sequence[object]], Mapping[str, object]]:
    """The values of every ruleset in the registry, by name, and the enumeration's report

    Registers the edition's plug-ins first; the enumeration needs the forms,
    which need the stand-in site.
    """
    with site_stand_in.stand_in(edition):
        # Imported here: the stand-in binds the site's paths before the GUI loads.
        from tests.testlib.integration.value_enumeration import (  # ruff: ignore[import-outside-top-level]
            enumerate_registry,
            Report,
        )

        report = Report()
        rulesets = enumerate_registry(report, leaf_variants=True)
        if defects := report.defects():
            raise EnumerationDefects("\n".join(defects))
        return rulesets, report.as_literal()


def generate(edition: str, output: Path, serial: int) -> Path:
    """Enumerate, finish, write the dataset, say what to do with it"""
    base_version = cmk_version.__version__
    enumerated, report = enumerate_rulesets(Edition.from_long_edition(edition))
    if defects := _no_value_defects(enumerated):
        raise EnumerationDefects("\n".join(defects))
    with_items, filled = dataset.with_enforced_service_items(
        {name: values for name, values in enumerated.items() if values}
    )
    report = {**report, "enforced_service_items": filled}
    logger.info("%d enforced service ruleset(s) had an empty item, filled in", len(filled))
    rulesets = dataset.without_mirrored_enforced_services(with_items)
    dropped = {
        name: [reason for _value, reason in drops]
        for name, drops in _mapping(report["dropped"]).items()
    }
    for key in (
        "uncovered",
        "unhandled_valuespecs",
        "macro_fields_without_macro",  # fields promising macros whose validator refused one
    ):
        if report.get(key):
            logger.info("%s: %r", key, report[key])
    for name, reasons in sorted(dropped.items()):
        logger.warning(
            "%s: the base release rejects %d candidate(s): %s", name, len(reasons), reasons[0]
        )

    path = output / dataset.file_name(base_version, edition, serial)
    dataset.write(
        path,
        edition=edition,
        base_version=base_version,
        generator_commit=_generator_commit(),
        rulesets=rulesets,
        dropped=dropped,
        report=report,
    )
    logger.info(
        "%s %s: %d rulesets, %d values -> %s",
        base_version,
        edition,
        len(rulesets),
        sum(len(values) for values in rulesets.values()),
        path,
    )
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    repo = f"rule_values_{edition}_{base_version.replace('.', '_')}"
    logger.info(
        "%s",
        f"\n{path}\n"
        f"  sha256: {sha256}\n"
        "  pins.bzl entry:\n"
        f'    struct(edition = "{edition}", base_version = "{base_version}",'
        f' file = "{path.name}", sha256 = "{sha256}"),\n'
        f'  use_repo entry in MODULE.bazel: "{repo}",\n'
        "  upload (with NEXUS_USERNAME and NEXUS_PASSWORD in the environment):\n"
        "    source buildscripts/scripts/nexus_upload.sh && nexus_init && write_netrc"
        f' && upload_nexus {path}; rm -f "$NETRC"\n',
    )
    return path


def _no_value_defects(enumerated: Mapping[str, Sequence[object]]) -> Sequence[str]:
    """Rulesets without a value NO_VALUES does not explain, and entries of it with values"""
    empty = {name for name, values in enumerated.items() if not values}
    return [
        *(
            f"{name}: no value enumerated; teach the enumeration its form, or list the"
            " ruleset in NO_VALUES with the reason"
            for name in sorted(empty - set(NO_VALUES))
        ),
        *(
            f"{name}: listed in NO_VALUES ({NO_VALUES[name]}) but has values: remove the entry"
            for name in sorted(set(NO_VALUES) & set(enumerated) - empty)
        ),
    ]


def _mapping(value: object) -> Mapping[str, Sequence[tuple[object, str]]]:
    assert isinstance(value, dict)
    return value


def _workspace() -> Path:
    """The checkout: `bazel run` starts in the runfiles tree, not in it"""
    return Path(os.environ.get("BUILD_WORKSPACE_DIRECTORY", "."))


def _generator_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            cwd=_workspace(),
        ).stdout.strip()
    except OSError, subprocess.CalledProcessError:
        return "unknown"


def main(argv: Sequence[str]) -> int:
    logging.basicConfig(format="%(levelname)s %(message)s")
    logger.setLevel(logging.INFO)  # the GUI's setup raises the root logger's level
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--edition",
        default=os.environ.get("EDITION"),
        choices=ALL_EDITIONS,
        help="long edition name; --cmk_edition sets it",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=lambda arg: _workspace() / arg,
        help="directory for the dataset",
    )
    parser.add_argument("--serial", type=int, default=1, help="next one if the name is taken")
    args = parser.parse_args(argv)
    if args.edition is None:
        parser.error("--edition is needed when --cmk_edition did not set EDITION")

    args.output.mkdir(parents=True, exist_ok=True)
    try:
        generate(args.edition, args.output, args.serial)
    except EnumerationDefects as exc:
        raise SystemExit(f"no dataset: the enumeration could not handle\n{exc}") from exc
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
