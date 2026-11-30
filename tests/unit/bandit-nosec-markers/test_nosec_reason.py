#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

NAME = b"b\xffd.py"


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


def _nosec_reason(checkout: Path, *command: str, **env: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            sys.executable,
            os.environ["NOSEC_REASON"],
            "--doc",
            str(checkout / "exclusions.md"),
            *command,
            # Nothing excluded, also not the default "tests", which the temp path could contain
            "--exclude",
            "",
            str(checkout),
        ],
        env={**os.environ, **env},
        capture_output=True,
        check=False,
    )


def _language_locale() -> str | None:
    """A UTF-8 locale of a language, in which Python doesn't print surrogates by itself"""
    locales = subprocess.run(["locale", "-a"], capture_output=True, text=True, check=False).stdout
    return next(iter(re.findall(r"^[a-z]{2}_[A-Z]{2}\.utf-?8$", locales, re.I | re.M)), None)


def test_stops_with_the_error_of_find_python_files(tmp_path: Path) -> None:
    checkout = _checkout(
        tmp_path,
        "echo \"$PWD/packages/module.py\"\necho 'grep: x.py: Permission denied' >&2\nexit 1",
    )

    result = _nosec_reason(checkout, "local-check")

    assert result.returncode != 0
    assert b"grep: x.py: Permission denied" in result.stderr


def test_stops_with_the_error_of_find_below_packages(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, 'echo "$PWD/packages/module.py"')
    (checkout / "packages" / "loop").symlink_to(".")

    result = _nosec_reason(checkout, "local-check")

    assert result.returncode != 0
    assert b"packages/loop" in result.stderr


def test_checks_a_file_whose_name_is_no_utf8(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, "printf '%s/b\\377d.py\\n' \"$PWD\"")
    (checkout / os.fsdecode(NAME)).write_text("x = 1  # nosec\n")

    result = _nosec_reason(checkout, "local-check")

    assert b"not_annotated=1;" in result.stdout


def test_checks_a_line_that_is_no_utf8(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, 'echo "$PWD/module.py"')
    (checkout / "module.py").write_bytes(b'x = 1  # nosec\ny = "\xff"  # nosec\n')

    # In a UTF-8 locale, as on developer machines and in CI
    result = _nosec_reason(checkout, "local-check", LC_ALL="C.UTF-8")

    assert b"not_annotated=2;" in result.stdout


@pytest.mark.skipif(_language_locale() is None, reason="needs a UTF-8 locale of a language")
def test_shows_a_file_whose_name_is_no_utf8_also_outside_of_utf8_mode(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, "printf '%s/b\\377d.py\\n' \"$PWD\"")
    (checkout / os.fsdecode(NAME)).write_text("x = 1  # nosec\n")

    result = _nosec_reason(checkout, "check", LC_ALL=_language_locale() or "", PYTHONUTF8="0")

    assert bytes(checkout) + b"/" + NAME + b":1" in result.stdout


def test_ripgrep_finds_a_file_whose_name_is_no_utf8(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, "true")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # As rg reports the file
    rg = bin_dir / "rg"
    rg.write_text(
        "#!/bin/sh\nfor root; do :; done\nprintf '%s/b\\377d.py:1:x = 1  # nosec\\n' \"$root\"\n"
    )
    rg.chmod(0o755)

    result = _nosec_reason(checkout, "check", "--rg", PATH=f"{bin_dir}:{os.environ['PATH']}")

    assert bytes(checkout) + b"/" + NAME + b":1" in result.stdout
