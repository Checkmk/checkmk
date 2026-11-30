#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
import sys
from pathlib import Path


def _checkout(tmp_path: Path, find_python_files: str) -> Path:
    """A checkout with a file in packages/, whose scripts/find-python-files runs the commands"""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "exclusions.md").touch()
    (checkout / "packages").mkdir()
    (checkout / "packages" / "module.py").touch()
    (checkout / "scripts").mkdir()
    script = checkout / "scripts" / "find-python-files"
    script.write_text(f"#!/bin/sh\n{find_python_files}\n")
    script.chmod(0o755)
    return checkout


def _local_check(checkout: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            os.environ["NOSEC_REASON"],
            "--doc",
            str(checkout / "exclusions.md"),
            "local-check",
            str(checkout),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_stops_with_the_error_of_find_python_files(tmp_path: Path) -> None:
    checkout = _checkout(
        tmp_path,
        "echo \"$PWD/packages/module.py\"\necho 'grep: x.py: Permission denied' >&2\nexit 1",
    )

    result = _local_check(checkout)

    assert result.returncode != 0
    assert "grep: x.py: Permission denied" in result.stderr


def test_stops_with_the_error_of_find_below_packages(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, 'echo "$PWD/packages/module.py"')
    (checkout / "packages" / "loop").symlink_to(".")

    result = _local_check(checkout)

    assert result.returncode != 0
    assert "packages/loop" in result.stderr
