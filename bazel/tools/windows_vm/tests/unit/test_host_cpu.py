# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from pathlib import Path

import pytest
import take_cpu_fingerprint
from qemu_windows.errors import VmError
from qemu_windows.host_cpu import check, check_host, host_props, take

PROBE = '{"execute": "query-cpu-model-expansion"}\n'
FINGERPRINT = json.dumps(
    {"probe": PROBE, "volatile": ["apic-id"], "props": {"avx2": True, "family": 6, "model": 154}}
)


def test_matching_cpu_passes() -> None:
    check(FINGERPRINT, {"avx2": True, "family": 6, "model": 154})


def test_changed_cpu_names_the_differing_properties() -> None:
    with pytest.raises(VmError, match=r"no longer matches the CPU fingerprint \(avx2, vmx\)"):
        check(FINGERPRINT, {"avx2": False, "family": 6, "model": 154, "vmx": True})


def test_changed_cpu_is_refreshed_through_the_repository_rule_by_default() -> None:
    with pytest.raises(VmError, match="bazel fetch --force --repo=@qemu_host_cpu$"):
        check(FINGERPRINT, {"avx2": False, "family": 6, "model": 154})


def test_changed_cpu_is_refreshed_with_the_fingerprints_own_command() -> None:
    fingerprint = json.dumps(json.loads(FINGERPRINT) | {"refresh": "bazel run //:update"})
    with pytest.raises(VmError, match="does not fit it: bazel run //:update;"):
        check(fingerprint, {"avx2": False, "family": 6, "model": 154})


def test_changed_cpu_of_a_workers_fingerprint_suspects_workers_that_differ() -> None:
    fingerprint = json.dumps(json.loads(FINGERPRINT) | {"refresh": "bazel run //:update"})
    with pytest.raises(
        VmError, match="if that recurs, the remote executor's workers differ in CPU$"
    ):
        check(fingerprint, {"avx2": False, "family": 6, "model": 154})


def test_fingerprint_taken_without_kvm_is_refused_with_the_refetch_hint() -> None:
    with pytest.raises(VmError, match="out of date: bazel fetch --force --repo=@qemu_host_cpu"):
        check("no-kvm: /dev/kvm was missing\n", {})


def test_fingerprint_qemu_failed_is_not_called_out_of_date() -> None:
    with pytest.raises(VmError, match="QEMU failed although /dev/kvm was usable") as error:
        check("no-kvm: QEMU exited 1: boom\n", {})
    assert "out of date" not in str(error.value)


def _qemu(tmp_path: Path, props: dict[str, object]) -> Path:
    """Stands in for QEMU: answers the probe with a CPU model of props."""
    qemu = tmp_path / "qemu"
    reply = {"return": {"model": {"props": props}}}
    qemu.write_text(f"#!/bin/sh\ncat >/dev/null\necho '{json.dumps(reply)}'\n")
    qemu.chmod(0o755)
    return qemu


def test_host_props_leave_out_what_the_fingerprint_calls_volatile(tmp_path: Path) -> None:
    qemu = _qemu(tmp_path, {"apic-id": 3, "avx2": True})
    assert host_props(qemu, PROBE, ["apic-id"]) == {"avx2": True}


def test_taken_fingerprint_is_the_same_text_whatever_the_order(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    qemu_a = _qemu(tmp_path / "a", {"apic-id": 3, "avx2": True, "family": 6})
    qemu_b = _qemu(tmp_path / "b", {"family": 6, "avx2": True, "apic-id": 3})
    assert take(qemu_a, PROBE, ["apic-id", "core-id"], "r") == take(
        qemu_b, PROBE, ["core-id", "apic-id"], "r"
    )


def test_unreadable_cpu_is_refreshed_with_the_fingerprints_own_command(tmp_path: Path) -> None:
    qemu = tmp_path / "qemu"
    qemu.write_text("#!/bin/sh\nexit 1\n")
    qemu.chmod(0o755)
    fingerprint = tmp_path / "fingerprint.json"
    fingerprint.write_text(json.dumps(json.loads(FINGERPRINT) | {"refresh": "bazel run //:update"}))
    with pytest.raises(VmError, match="since the CPU fingerprint was taken: bazel run //:update$"):
        check_host(qemu, fingerprint)


def _take_with_the_tool(tmp_path: Path, props: dict[str, object]) -> str:
    out = tmp_path / "fingerprint.json"
    code = take_cpu_fingerprint.main(
        ["--qemu", str(_qemu(tmp_path, props)), "--probe", PROBE]
        + ["--volatile", "apic-id", "--volatile", "core-id"]
        + ["--refresh", "bazel run //:update", "--out", str(out)]
    )
    assert code == 0
    return out.read_text()


def test_tools_fingerprint_matches_the_cpu_without_its_volatile_properties(
    tmp_path: Path,
) -> None:
    fingerprint = _take_with_the_tool(tmp_path, {"apic-id": 3, "core-id": 1, "avx2": True})
    check(fingerprint, {"avx2": True})


def test_tools_fingerprint_names_its_refresh_command(tmp_path: Path) -> None:
    fingerprint = _take_with_the_tool(tmp_path, {"avx2": True})
    with pytest.raises(VmError, match="does not fit it: bazel run //:update;"):
        check(fingerprint, {"avx2": False})


def test_tool_writes_nothing_when_the_cpu_cannot_be_read(tmp_path: Path) -> None:
    qemu = tmp_path / "qemu"
    qemu.write_text("#!/bin/sh\nexit 1\n")
    qemu.chmod(0o755)
    out = tmp_path / "fingerprint.json"
    code = take_cpu_fingerprint.main(
        ["--qemu", str(qemu), "--probe", PROBE, "--refresh", "r", "--out", str(out)]
    )
    assert (code, out.exists()) == (1, False)
