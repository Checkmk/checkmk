#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Run this repository's own lint checks on one Bazel target.

This is the checker behind the Bazel aspect in `repo_checks.bzl` (same
package). The aspect runs it once per target, with the checks that apply to
the target:

    --deballast-spec SPEC        deps the target's own srcs don't import,
                                 see deballast.py
    --license-header FILE...     the copyright header of each file
    --python-extension FILE...   Python sources without a .py extension

At least one of them is required. Arguments can come from a file, one per
line, named as @FILE.

Output follows the aspect_rules_lint contract: a human-readable report in
--human (empty when nothing is found), and a SARIF 2.1.0 document with one
run per check in --machine. With --human-exit-code/--machine-exit-code (only
valid together) the result code (1 for findings, 0 otherwise) goes to those
files and the process exits 0; without them the process itself exits 1 on
findings (aspect_rules_lint fail-on-violation mode).
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, NamedTuple

from cmk.repo_checks import deballast, license_header_checker, python_extension_checker

_SARIF_SCHEMA: Final = (
    "https://raw.githubusercontent.com/oasis-tcs/sarif-spec/master/Schemata/sarif-schema-2.1.0.json"
)


class _CheckResult(NamedTuple):
    found: bool
    human: str
    sarif_run: dict[str, object]


def _run_deballast(spec_path: Path) -> _CheckResult:
    spec = deballast.load_target_spec(spec_path)
    deps = [deballast.load_dep_info(Path(p)) for p in spec.dep_json_paths]
    unused = deballast.analyze_spec(spec, deps)
    stale = deballast.stale_keeps(spec)
    return _CheckResult(
        found=bool(unused or stale),
        human=deballast.human_report(spec.label, unused, stale),
        sarif_run=deballast.sarif_run(spec, unused, stale),
    )


def _run_license_header(paths: Sequence[str]) -> _CheckResult:
    violations = license_header_checker.find_violations(paths)
    return _CheckResult(
        found=bool(violations),
        human=license_header_checker.human_report(violations),
        sarif_run=license_header_checker.sarif_run(violations),
    )


def _run_python_extension(paths: Sequence[str]) -> _CheckResult:
    violations = python_extension_checker.find_violations(paths)
    return _CheckResult(
        found=bool(violations),
        human=python_extension_checker.human_report(violations),
        sarif_run=python_extension_checker.sarif_run(violations),
    )


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else "", fromfile_prefix_chars="@"
    )
    parser.add_argument("--human", type=Path, required=True, help="Human-readable report file")
    parser.add_argument("--machine", type=Path, required=True, help="SARIF report file")
    parser.add_argument(
        "--human-exit-code",
        type=Path,
        default=None,
        help="File to receive the result code; without it, exit 1 on findings",
    )
    parser.add_argument(
        "--machine-exit-code",
        type=Path,
        default=None,
        help="File to receive the result code; without it, exit 1 on findings",
    )
    parser.add_argument(
        "--deballast-spec", type=Path, default=None, help="Check the deps of this target spec"
    )
    parser.add_argument(
        "--license-header",
        nargs="+",
        default=[],
        metavar="FILE",
        help="Check the license headers of these files",
    )
    parser.add_argument(
        "--python-extension",
        nargs="+",
        default=[],
        metavar="FILE",
        help="Check that these files have a .py extension if they hold Python code",
    )
    args = parser.parse_args(argv)
    if (args.human_exit_code is None) != (args.machine_exit_code is None):
        parser.error("--human-exit-code and --machine-exit-code must be given together")
    if args.deballast_spec is None and not args.license_header and not args.python_extension:
        # The aspect writes empty reports itself when no check applies, so a
        # call without checks is a bug.
        parser.error(
            "at least one of --deballast-spec, --license-header and --python-extension is required"
        )
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)

    results = []
    if args.deballast_spec is not None:
        results.append(_run_deballast(args.deballast_spec))
    if args.license_header:
        results.append(_run_license_header(args.license_header))
    if args.python_extension:
        results.append(_run_python_extension(args.python_extension))

    human = "".join(r.human for r in results)
    args.human.write_text(human)
    args.machine.write_text(
        json.dumps(
            {"$schema": _SARIF_SCHEMA, "version": "2.1.0", "runs": [r.sarif_run for r in results]},
            indent=2,
        )
    )

    result = 1 if any(r.found for r in results) else 0
    if args.human_exit_code is None:
        # aspect_rules_lint fail-on-violation mode: the action itself fails.
        sys.stderr.write(human)
        return result
    args.human_exit_code.write_text(f"{result}\n")
    args.machine_exit_code.write_text(f"{result}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
