#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The Linux agent package that every site ships, and the agent controller in it."""

import gzip
import json
import os
import subprocess
import tarfile
from pathlib import Path


def _unpack_package(target: Path) -> Path:
    """Unpack the package and its agent controller as the package scripts would.

    Returns the installation directory.
    """
    with tarfile.open(os.environ["AGENT_PKG_BUILDROOT"]) as package:
        package.extractall(target, filter="data")
    install_dir = target / "opt/checkmk/agent/default"
    controller = install_dir / "package/bin/cmk-agent-ctl"
    controller.write_bytes(
        gzip.decompress((install_dir / "package/agent/cmk-agent-ctl.gz").read_bytes())
    )
    controller.chmod(0o755)
    return install_dir


def test_controller_finds_its_runtime_files_below_the_installation_directory(
    tmp_path: Path,
) -> None:
    install_dir = _unpack_package(tmp_path)
    (install_dir / "runtime/controller/allow-legacy-pull").touch()

    status = subprocess.run(
        [install_dir / "package/bin/cmk-agent-ctl", "status", "--json", "--no-query-remote"],
        capture_output=True,
        check=False,
        text=True,
    )

    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["allow_legacy_pull"]
