#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

import pytest

POST_INSTALL = Path(__file__).parent.parent / "post-install"

# Path of a program, relative to the version directory
type ProgramPath = str

# Capability set as setcap expects it, e.g. cap_net_raw+ep
type Capability = str

CAPABILITIES: Final[Mapping[ProgramPath, Capability]] = {
    "bin/mkeventd_open514": "cap_net_bind_service+ep",
    "lib/nagios/plugins/check_icmp": "cap_net_raw+ep",
    "lib/nagios/plugins/check_dhcp": "cap_net_raw,cap_net_bind_service=+ep",
    "lib/cmc/icmpsender": "cap_net_raw+ep",
    "lib/cmc/icmpreceiver": "cap_net_raw+ep",
}

# What a package without the CMC ships
WITHOUT_CMC: Final[Sequence[ProgramPath]] = [
    p for p in CAPABILITIES if not p.startswith("lib/cmc/")
]


def _install_stubs(bin_dir: Path, log: Path) -> None:
    """Replace setcap and chgrp, which need privileges, by commands that log their calls"""
    bin_dir.mkdir()
    for command in ("setcap", "chgrp"):
        stub = bin_dir / command
        stub.write_text(f'#!/bin/sh\necho "{command} $*" >> "{log}"\n')
        stub.chmod(0o755)


def _run_post_install(version_dir: Path, tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    log.touch()
    bin_dir = tmp_path / "stubs"
    _install_stubs(bin_dir, log)

    subprocess.run(
        ["/bin/bash", str(POST_INSTALL)],
        cwd=version_dir,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        check=True,
    )
    return log.read_text().splitlines()


def _create_program(version_dir: Path, program: ProgramPath) -> None:
    path = version_dir / program
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(0o755)


@pytest.mark.parametrize("program, capability", CAPABILITIES.items())
def test_program_gets_its_capability(
    tmp_path: Path, program: ProgramPath, capability: Capability
) -> None:
    version_dir = tmp_path / "version"
    _create_program(version_dir, program)

    calls = _run_post_install(version_dir, tmp_path)

    # chgrp clears file capabilities, so setcap has to come after it
    assert calls == [f"chgrp omd {program}", f"setcap {capability} {program}"]


@pytest.mark.parametrize("program", CAPABILITIES)
def test_others_cannot_run_the_program(tmp_path: Path, program: ProgramPath) -> None:
    version_dir = tmp_path / "version"
    _create_program(version_dir, program)

    _run_post_install(version_dir, tmp_path)

    assert (version_dir / program).stat().st_mode & 0o777 == 0o750


@pytest.mark.parametrize(
    "installed",
    [
        pytest.param([], id="nothing-installed"),
        pytest.param(WITHOUT_CMC, id="without-cmc"),
    ],
)
def test_only_installed_programs_are_touched(
    tmp_path: Path, installed: Sequence[ProgramPath]
) -> None:
    version_dir = tmp_path / "version"
    version_dir.mkdir()
    for program in installed:
        _create_program(version_dir, program)

    calls = _run_post_install(version_dir, tmp_path)

    assert sorted(calls) == sorted(
        call
        for program in installed
        for call in (f"chgrp omd {program}", f"setcap {CAPABILITIES[program]} {program}")
    )
