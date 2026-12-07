#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Export each feature flag's removal ticket for Compass.

The nightly coverage job writes the export to devdocs, where Compass reads it,
looks the tickets up in Jira and shows which ones are overdue or have no due date.
The export holds only what the repository knows; owner, status and due date
are in the ticket.

Bump :data:`FORMAT_VERSION` when the format changes in a way Compass must notice.
"""

import argparse
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import assert_never, Final, Literal

from cmk.flags.descriptions import (
    DeprecatedFeature,
    ExperimentalFeature,
    FallbackToPrevious,
    Feature,
    features,
    UnfinishedFeature,
)

FORMAT_VERSION: Final = 1

type Stage = Literal["unfinished", "experimental", "fallback", "deprecated"]


def stage(feature: Feature) -> Stage:
    match feature:
        case UnfinishedFeature():
            return "unfinished"
        case ExperimentalFeature():
            return "experimental"
        case FallbackToPrevious():
            return "fallback"
        case DeprecatedFeature():
            return "deprecated"
        case other:
            assert_never(other)


def report(flags: Mapping[str, Feature], *, commit: str) -> dict[str, object]:
    """The export: one entry per flag, ordered by name."""
    return {
        "version": FORMAT_VERSION,
        "commit": commit,
        "flags": [
            {"name": name, "stage": stage(feature), "ticket": feature.ticket}
            for name, feature in sorted(flags.items())
        ],
    }


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Where to write the JSON. Give an absolute path: bazel run changes the directory.",
    )
    parser.add_argument("--commit", required=True, help="The commit the export was made from.")
    args = parser.parse_args(argv)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report(features(), commit=args.commit), indent=2) + "\n")


if __name__ == "__main__":
    main()
