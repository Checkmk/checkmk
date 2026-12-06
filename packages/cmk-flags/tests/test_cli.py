#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from cmk.flags.cli import main
from cmk.flags.config import flag_names, FlagConfig, site_config_file, write

# No flags declared means no cases, not a failing test.
_DECLARED_FLAGS = pytest.mark.parametrize("flag", sorted(flag_names()))
_UNDECLARED_FLAG = "exp_not_declared"


@pytest.fixture(name="omd_root")
def fixture_omd_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMD_ROOT", str(tmp_path))
    site_config_file(tmp_path).parent.mkdir(parents=True)
    return tmp_path


@_DECLARED_FLAGS
def test_a_flag_that_is_on_exits_with_0(omd_root: Path, flag: str) -> None:
    write(FlagConfig.parse({flag: True}), site_config_file(omd_root))

    assert main(["enabled", flag]) == 0


@_DECLARED_FLAGS
def test_a_flag_that_is_off_exits_with_1(omd_root: Path, flag: str) -> None:
    write(FlagConfig(), site_config_file(omd_root))

    assert main(["enabled", flag]) == 1


@_DECLARED_FLAGS
@pytest.mark.usefixtures("omd_root")
def test_a_flag_without_a_file_is_off(flag: str) -> None:
    assert main(["enabled", flag]) == 1


@dataclass(frozen=True)
class _ConfigWithDerivedFlag(FlagConfig):
    """Stand-in with a derived flag, since ``FlagConfig`` declares none."""

    exp_no_ai_assistant: bool = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "exp_no_ai_assistant", not self.exp_ai_assistant)


@pytest.mark.usefixtures("omd_root")
def test_a_derived_flag_can_be_queried() -> None:
    assert (
        main(["enabled", "exp_no_ai_assistant"], read_flags=lambda _: _ConfigWithDerivedFlag()) == 0
    )


@pytest.mark.usefixtures("omd_root")
def test_an_undeclared_flag_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["enabled", _UNDECLARED_FLAG]) == 2
    assert _UNDECLARED_FLAG in capsys.readouterr().err


@pytest.mark.parametrize("omd_root", [None, ""], ids=["unset", "empty"])
def test_outside_a_site_is_an_error(monkeypatch: pytest.MonkeyPatch, omd_root: str | None) -> None:
    if omd_root is None:
        monkeypatch.delenv("OMD_ROOT", raising=False)
    else:
        monkeypatch.setenv("OMD_ROOT", omd_root)

    assert main(["enabled", _UNDECLARED_FLAG]) == 2
