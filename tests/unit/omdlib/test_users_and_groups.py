#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import subprocess
from collections.abc import Callable, Sequence

import pytest

from omdlib.users_and_groups import groupdel, userdel, UserDeletionError

Run = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def failing_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, returncode=1)


def missing_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    raise FileNotFoundError(command[0])


@pytest.mark.parametrize("delete", [groupdel, userdel])
@pytest.mark.parametrize("run", [failing_command, missing_command])
def test_failed_deletion_raises_user_deletion_error(
    delete: Callable[[str, Run], None], run: Run
) -> None:
    with pytest.raises(UserDeletionError):
        delete("root", run)
