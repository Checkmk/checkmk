#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The action behind qemu_cpu_fingerprint(): writes the CPU fingerprint of the
host it runs on (qemu_windows/host_cpu.py)."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from qemu_windows import host_cpu, machine
from qemu_windows.errors import VmError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Takes this host's CPU fingerprint.")
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--probe", required=True, help="the QMP commands that read the CPU")
    parser.add_argument("--volatile", action="append", default=[], help="a property left out")
    parser.add_argument("--refresh", required=True, help="the command that takes it anew")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        args.out.write_text(_take(args))
    except VmError as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    return 0


def _take(args: argparse.Namespace) -> str:
    try:
        return host_cpu.take(args.qemu, args.probe, args.volatile, args.refresh)
    except VmError:
        # Unusable KVM is the likeliest cause: its own message says what to do.
        machine.check_kvm()
        raise


if __name__ == "__main__":
    sys.exit(main())
