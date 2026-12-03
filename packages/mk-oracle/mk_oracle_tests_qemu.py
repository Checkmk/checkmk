#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""mk-oracle-tests-qemu: mk-oracle's Windows test binaries (lib unit tests
and component tests), in a Windows test VM, against a real database.

Endpoints: CI_ORA2_DB_TEST (required) and CI_ORA1_DB_TEST (optional, a
second endpoint with its own credentials, e.g. sys as sysdba), each read
from the file whose absolute path is in CI_ORA2_DB_TEST_FILE or
CI_ORA1_DB_TEST_FILE (qemu_windows.tier.read_file_named_in). Bazel passes
on only those paths, never an endpoint, whose password would go into the
action, the remote store and the cache key. Without CI_ORA2_DB_TEST_FILE
the default file applies: the local Docker database
(tests/files/docker/run-db.sh -v 23). The CI cluster's Buildbarn worker
sets CI_ORA2_DB_TEST_FILE to a file of its own, CI's database. A localhost
endpoint becomes 10.0.2.2, which is how the guest reaches the host.

Tests that return without testing anything when their environment is
missing would count as passed; they are skipped by name instead: always
the ones in the skip file, test_connection_with_explicit_sysdba_role
without CI_ORA1_DB_TEST.

The guest gets qemu_tests_stage (BUILD) and runs rust-test-qemu.cmd; see
qemu_windows/tier.py for how.

Usage: mk_oracle_tests_qemu.py <skip-file> <default-endpoint-file>
"""

import os
import socket
import sys
from pathlib import Path

from qemu_windows import tier

_NOTHING_ANSWERS = """\
error: {name}: nothing answers on localhost:{port}. Start the local
       database with packages/mk-oracle/tests/files/docker/run-db.sh -v 23,
       or export CI_ORA2_DB_TEST_FILE with the absolute path of a file
       that holds another endpoint, not under /tmp (which the sandbox
       hides).
"""


def main(argv: list[str]) -> int:
    skip_file, default_endpoint = map(Path, argv)
    try:
        ora2 = tier.read_file_named_in(os.environ, "CI_ORA2_DB_TEST_FILE", default_endpoint)
        ora1 = tier.read_file_named_in(os.environ, "CI_ORA1_DB_TEST_FILE")
    except tier.SecretFileError as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    endpoints = {"CI_ORA2_DB_TEST": ora2}
    skip = tier.read_list(skip_file)
    if ora1:
        endpoints["CI_ORA1_DB_TEST"] = ora1
    else:
        sys.stdout.write(
            "skipping test_connection_with_explicit_sysdba_role: needs CI_ORA1_DB_TEST\n"
        )
        skip.append("test_connection_with_explicit_sysdba_role")
    env = {}
    for name, value in endpoints.items():
        if (port := _silent_local_port(value)) is not None:
            sys.stderr.write(_NOTHING_ANSWERS.format(name=name, port=port))
            return 1
        try:
            env[name] = tier.cmd_literal(_guest_endpoint(value))
        except ValueError as e:
            sys.stderr.write(f"error: {name}: {e}\n")
            return 1
    return tier.run(
        "ora",
        script="rust-test-qemu.cmd",
        args=tier.skip_args(skip),
        env=env,
    )


def _silent_local_port(endpoint: str) -> int | None:
    """The port of a localhost endpoint where nothing answers, else None:
    before a VM starts for tests that would only time out."""
    fields = endpoint.split(":")
    if fields[0] not in ("localhost", "127.0.0.1") or len(fields) < 4 or not fields[3].isdigit():
        return None
    port = int(fields[3])
    try:
        socket.create_connection(("127.0.0.1", port), timeout=3).close()
    except OSError:
        return port
    return None


def _guest_endpoint(endpoint: str) -> str:
    """The guest reaches the host's loopback (the Docker database) as
    10.0.2.2. Only the host field (the first one) is rewritten."""
    host, sep, rest = endpoint.partition(":")
    return f"10.0.2.2{sep}{rest}" if host in ("localhost", "127.0.0.1") else endpoint


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
