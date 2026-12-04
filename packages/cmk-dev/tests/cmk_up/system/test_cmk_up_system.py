#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Every shipped cmk-up example, run for real with --verify: build, verify, revert.

Slow (hours: 03 and 08 install versions through apt), serial only, and it needs root
without a terminal prompt (`sudo -v` in the same terminal, or SUDO_ASKPASS). The
Bazel sandbox has no root: `bazel test //packages/cmk-dev:cmk_up_system` (tagged
manual) skips every test. Run it by hand instead:

    sudo -v && pytest -p no:xdist \
        packages/cmk-dev/tests/cmk_up/system/test_cmk_up_system.py -v --durations=0

The times land in packages/cmk-dev/cmk-up-system-times.json (ignored by git).
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from cmk_up import cli as cmk_up

CMK_DEV = Path(__file__).resolve().parents[3]
TIMES = CMK_DEV / "cmk-up-system-times.json"
TIMEOUT = 45 * 60  # 03-versions and 08-everything install versions through apt
GRACE = 15 * 60  # after the timeout's SIGINT: the revert may remove versions
EXAMPLES = sorted(cmk_up.example_playbooks().items())


def _root_without_prompt() -> bool:
    return bool(os.environ.get("SUDO_ASKPASS")) or (
        subprocess.run(["/usr/bin/sudo", "-n", "true"], capture_output=True, check=False).returncode
        == 0
    )


@pytest.fixture(scope="module", autouse=True)
def _prerequisites() -> None:
    # Checked only once the tests are selected: collecting them must not need sudo, CI has none
    if os.environ.get("PYTEST_XDIST_WORKER"):
        pytest.skip("the examples share sites and versions: run with -p no:xdist")
    if not _root_without_prompt():
        pytest.skip(
            "needs root without a prompt: run `sudo -v` in this terminal or set SUDO_ASKPASS"
        )


@pytest.fixture(scope="module")
def times() -> Iterator[dict[str, dict[str, object]]]:
    """Per example: exit code and seconds, written out once the module is through."""
    collected: dict[str, dict[str, object]] = {}
    yield collected
    TIMES.write_text(json.dumps(collected, indent=2) + "\n", encoding="utf-8")


def _run(argv: list[str]) -> int | None:
    """The exit code, or None after a timeout - interrupted like Ctrl-C, so cmk-up reverts."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL) as proc:  # noqa: S603 - fixed argv
        try:
            return proc.wait(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=GRACE)
            except subprocess.TimeoutExpired:
                proc.kill()
            return None


@pytest.mark.parametrize("playbook", [path for _, path in EXAMPLES], ids=[n for n, _ in EXAMPLES])
def test_example_builds_verifies_and_reverts(
    playbook: Path,
    tmp_path: Path,
    times: dict[str, dict[str, object]],
    record_property: Callable[[str, object], None],
) -> None:
    """The example exits 0 with --verify: every step done, every declared object found."""
    report, log_file = tmp_path / "report.json", tmp_path / "cmk-up.log"
    config = tmp_path / "cmk-up.toml"  # empty: ~/.config/cmk-up.toml must not change the run
    config.touch()
    started = time.monotonic()
    rc = _run(
        [
            sys.executable,
            "-m",
            "cmk_up.cli",
            str(playbook),
            "--config",
            str(config),
            "--verify",
            "--no-keep",
            "--no-pause",
            "--no-tui",
            "--no-alert",
            "--report",
            str(report),
            "--log-file",
            str(log_file),
        ]
    )
    seconds = round(time.monotonic() - started, 1)
    times[playbook.stem] = {"rc": rc, "seconds": seconds}
    record_property("duration_s", seconds)
    rows = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else []
    failed = [row for row in rows if row.get("action") == "failed"]
    tail = log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
    assert rc == 0, (
        f"{playbook.name}: "
        + (f"exit code {rc}" if rc is not None else f"timed out ({TIMEOUT} s), interrupted")
        + f" after {seconds} s\n"
        f"failed rows: {json.dumps(failed, indent=1)}\n"
        "last log lines:\n" + "\n".join(tail.splitlines()[-40:])
    )
