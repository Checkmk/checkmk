#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Decisions of the rebuild of released Checkmk Docker images

A released image is rebuilt from its release's source tarball and package to get current
Ubuntu packages. The rebuild is published only if it fixes findings of the published image:
HIGH or CRITICAL ones on every run, any severity on the weekly run.

Rebuilds are identified by the tag <version>_<YYYYMMDD>.<build number>, with the build number of
the rebuild job (1 or higher); the release build itself is <version>_<YYYYMMDD>.0. "_" stands for
the "+" of Semantic Versioning build metadata, which Docker tags do not allow ("-" would mark a
pre-release).
"""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, Path(__file__).parent.parent.parent.as_posix())
from buildscripts.scripts.lib.artifact_names import (
    docker_bom_file_name,
    docker_image_file_name,
    latest_alias,
)

_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
_DAILY_SEVERITIES = frozenset({"CRITICAL", "HIGH"})

EXIT_INVALID_SCAN = 2


@dataclass(frozen=True)
class Finding:
    vuln_id: str
    package: str
    severity: str


@dataclass(frozen=True)
class Decision:
    publish: bool
    reason: str
    fixed: frozenset[Finding]


def _plain_version(version: str) -> str:
    """Drop build metadata like "+security" of security releases"""
    return version.split("+", 1)[0]


def suffixed_tag(version: str, build_date: date, build_number: int) -> str:
    return f"{_plain_version(version)}_{build_date:%Y%m%d}.{build_number}"


def rebuild_file_names(edition: str, suffix_tag: str) -> tuple[str, str]:
    """The image tarball and the BOM of a rebuild, named after its tag"""
    return docker_image_file_name(edition, suffix_tag), docker_bom_file_name(edition, suffix_tag)


def bom_symlinks(
    edition: str, branch_version: str, suffix_tag: str, *, latest: bool
) -> dict[str, str]:
    """The BOM symlinks of an edition's Docker image, pointing to the BOM of a rebuild, the
    symlinks the release job sets with "assert_build_artifacts.py dump_meta_artifacts_mapping".
    "latest" also points the symlink across all branches to it."""
    bom = rebuild_file_names(edition, suffix_tag)[1]
    aliases = [latest_alias(branch_version), *([latest_alias(None)] if latest else [])]
    return {docker_bom_file_name(edition, alias): bom for alias in aliases}


def parse_trivy_findings(report: object) -> frozenset[Finding]:
    """The findings of a trivy JSON report ("trivy image --format json")"""
    if not isinstance(report, Mapping):
        raise ValueError("The trivy report is no JSON object")
    results = report.get("Results")
    if not isinstance(results, list) or not all(isinstance(r, Mapping) for r in results):
        raise ValueError("The trivy report has no list of results")
    # Without a result for the OS packages trivy did not scan them, e.g. for an unknown OS
    if not any(result.get("Class") == "os-pkgs" for result in results):
        raise ValueError("The trivy report has no result for the OS packages")
    findings = set()
    for result in results:
        for vuln in result.get("Vulnerabilities") or []:
            findings.add(Finding(vuln["VulnerabilityID"], vuln["PkgName"], vuln["Severity"]))
    return frozenset(findings)


def fixed_findings(
    published: frozenset[Finding], rebuilt: frozenset[Finding]
) -> frozenset[Finding]:
    """Findings of the published image that the rebuilt one does not have. A finding is the
    vulnerability in a package: one whose severity differs between the reports is not fixed."""
    remaining = {(finding.vuln_id, finding.package) for finding in rebuilt}
    return frozenset(f for f in published if (f.vuln_id, f.package) not in remaining)


def decide(fixed: frozenset[Finding], *, weekly: bool, force: bool) -> Decision:
    if force:
        return Decision(True, "forced", fixed)
    if relevant := {f for f in fixed if f.severity in _DAILY_SEVERITIES}:
        return Decision(True, f"fixes {len(relevant)} HIGH/CRITICAL", fixed)
    if weekly and fixed:
        return Decision(True, f"weekly: fixes {len(fixed)} findings", fixed)
    return Decision(False, "no relevant update", fixed)


def files_to_delete(
    existing: Iterable[str], edition: str, version: str, keep: int = 2
) -> list[str]:
    """The files of older rebuilds of a version, hash files included: all but the newest `keep`
    builds. Release files (without build suffix) are never returned."""
    tag = re.compile(rf"{re.escape(_plain_version(version))}_(\d{{8}})\.(\d+)")
    # The file names of a rebuild with a placeholder tag, split around it
    marker = "\0"
    affixes = [name.split(marker) for name in rebuild_file_names(edition, marker)]
    builds: dict[tuple[str, int], list[str]] = {}
    for name in existing:
        base = name.removesuffix(".hash")
        for prefix, suffix in affixes:
            if (
                base.startswith(prefix)
                and base.endswith(suffix)
                and (match := tag.fullmatch(base[len(prefix) : len(base) - len(suffix)]))
            ):
                builds.setdefault((match.group(1), int(match.group(2))), []).append(name)
                break
    outdated = sorted(builds)[:-keep] if keep > 0 else sorted(builds)
    return [name for build in outdated for name in builds[build]]


def _summary(decision: Decision) -> dict[str, object]:
    fixed: dict[str, list[str]] = {}
    for finding in sorted(decision.fixed, key=lambda f: (f.vuln_id, f.package)):
        fixed.setdefault(finding.severity, []).append(f"{finding.vuln_id} {finding.package}")
    return {
        "publish": decision.publish,
        "reason": decision.reason,
        "fixed": {severity: fixed[severity] for severity in _SEVERITIES if severity in fixed},
    }


def _load_findings(path: Path) -> frozenset[Finding]:
    return parse_trivy_findings(json.loads(path.read_text()))


def _parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    decide_parser = commands.add_parser("decide", help="Decide whether to publish a rebuild")
    decide_parser.add_argument("--published", type=Path, required=True)
    decide_parser.add_argument("--rebuilt", type=Path, required=True)
    decide_parser.add_argument("--summary", type=Path, required=True)
    decide_parser.add_argument("--weekly", action="store_true")
    decide_parser.add_argument("--force", action="store_true")

    tag_parser = commands.add_parser("tag", help="Print the tag of a build")
    tag_parser.add_argument("--version", required=True)
    tag_parser.add_argument("--date", required=True, help="YYYYMMDD")
    tag_parser.add_argument("--build", type=int, required=True)

    retention_parser = commands.add_parser(
        "retention", help="Print the files of older rebuilds to delete, file names on stdin"
    )
    retention_parser.add_argument("--edition", required=True)
    retention_parser.add_argument("--version", required=True)
    retention_parser.add_argument("--keep", type=int, default=2)

    symlinks_parser = commands.add_parser(
        "bom_symlinks", help="Print the BOM symlinks to point to a rebuild, as JSON"
    )
    symlinks_parser.add_argument("--edition", required=True)
    symlinks_parser.add_argument("--branch_version", required=True)
    symlinks_parser.add_argument("--tag", required=True)
    symlinks_parser.add_argument(
        "--latest", action="store_true", help="The image is the latest of all branches"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = _parse_arguments(argv)
    match args.command:
        case "decide":
            try:
                fixed = fixed_findings(_load_findings(args.published), _load_findings(args.rebuilt))
            except (OSError, ValueError, KeyError, TypeError) as e:
                sys.stderr.write(f"Invalid trivy report: {e}\n")
                return EXIT_INVALID_SCAN
            decision = decide(fixed, weekly=args.weekly, force=args.force)
            summary = _summary(decision)
            args.summary.write_text(json.dumps(summary, indent=2) + "\n")
            sys.stdout.write(f"{json.dumps(summary, indent=2)}\n")
            sys.stdout.write("PUBLISH\n" if decision.publish else "SKIP\n")
        case "tag":
            build_date = datetime.strptime(args.date, "%Y%m%d").date()
            sys.stdout.write(f"{suffixed_tag(args.version, build_date, args.build)}\n")
        case "retention":
            names = [line.strip() for line in sys.stdin if line.strip()]
            for name in files_to_delete(names, args.edition, args.version, args.keep):
                sys.stdout.write(f"{name}\n")
        case "bom_symlinks":
            symlinks = bom_symlinks(args.edition, args.branch_version, args.tag, latest=args.latest)
            sys.stdout.write(f"{json.dumps(symlinks)}\n")
        case _:
            raise AssertionError(args.command)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
