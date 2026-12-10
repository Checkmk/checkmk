#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest

from cmk.astrein.checkers.unused_private_name import UnusedPrivateNameChecker
from cmk.astrein.engine import run_checkers
from cmk.astrein.framework import CheckerError


def _check(code: str) -> list[CheckerError]:
    return run_checkers(
        Path("/repo/cmk/module.py"), Path("/repo"), [UnusedPrivateNameChecker], source_code=code
    )


@pytest.mark.parametrize(
    "code, line",
    [
        pytest.param("_X = 1", 1, id="assignment"),
        pytest.param("_X: Final = 1", 1, id="annotated-assignment"),
        pytest.param("type _X = int", 1, id="type-statement"),
        pytest.param("def _f() -> None: ...", 1, id="function"),
        pytest.param("async def _f() -> None: ...", 1, id="async-function"),
        pytest.param("class _C: ...", 1, id="class"),
        pytest.param("__x = 1", 1, id="double-underscore"),
        pytest.param("try:\n    import a\nexcept ImportError:\n    _X = 1", 4, id="in-except"),
        pytest.param("_X = 1\n_X = 2", 1, id="rebound"),
    ],
)
def test_unread_private_name_is_reported_once_at_first_binding(code: str, line: int) -> None:
    assert [error.line for error in _check(code)] == [line]


def test_private_name_read_in_its_module_is_not_reported() -> None:
    assert _check("_X = 1\ndef f() -> int:\n    return _X") == []


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("X = 1", id="public"),
        pytest.param("_ = f()", id="underscore"),
        pytest.param("__version__ = '1'", id="dunder"),
        pytest.param("_a, b = f()", id="unpacking"),
        pytest.param("def f() -> None:\n    _x = 1", id="function-scope"),
        pytest.param("@pytest.fixture\ndef _f() -> None: ...", id="decorated"),
    ],
)
def test_unread_exempt_name_is_not_reported(code: str) -> None:
    assert _check(code) == []
