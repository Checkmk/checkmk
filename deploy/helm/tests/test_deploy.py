#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy.sh"


def test_help_works_without_cluster_tools() -> None:
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), "--help"], check=False, capture_output=True, text=True
    )

    assert result.returncode == 0 and "usage:" in result.stdout


@pytest.mark.parametrize(
    "arguments",
    [["--namespace", "UPPER"], ["--release", "bad/name"], ["--namespace"], ["--unknown"]],
)
def test_invalid_arguments_fail_before_contacting_cluster(arguments: list[str]) -> None:
    result = subprocess.run(
        ["/bin/bash", str(SCRIPT), *arguments],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
