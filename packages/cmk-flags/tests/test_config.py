#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import json
from dataclasses import dataclass, field, fields
from pathlib import Path

import pytest

from cmk.flags.config import (
    CONFIG_FILENAME,
    flag_names,
    FlagConfig,
    read,
    stored_flag_names,
    write,
)


def _all(value: bool) -> FlagConfig:
    return FlagConfig.parse(dict.fromkeys(flag_names(), value))


@dataclass(frozen=True)
class _ConfigWithDerivedFlag(FlagConfig):
    """Stand-in with a derived flag, since ``FlagConfig`` may declare none."""

    exp_no_ai_assistant: bool = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "exp_no_ai_assistant", not self.exp_ai_assistant)


def test_only_configurable_flags_are_initialized() -> None:
    # Derived flags must be init=False, or they would be neither read nor written.
    assert {f.name for f in fields(FlagConfig) if f.init} == flag_names()


def test_flags_are_disabled_by_default() -> None:
    assert flag_names() <= FlagConfig().disabled()


def test_switched_on_flags_are_not_disabled() -> None:
    assert _all(True).disabled().isdisjoint(flag_names())


@pytest.mark.parametrize("value", [1, "true", None, False])
def test_a_flag_not_set_to_true_is_off(value: object) -> None:
    assert FlagConfig.parse(dict.fromkeys(flag_names(), value)) == FlagConfig()


def test_a_derived_flag_that_is_off_is_disabled() -> None:
    assert "exp_no_ai_assistant" in _ConfigWithDerivedFlag(exp_ai_assistant=True).disabled()


def test_a_derived_flag_that_is_on_is_not_disabled() -> None:
    assert "exp_no_ai_assistant" not in _ConfigWithDerivedFlag().disabled()


def test_a_stored_value_of_a_derived_flag_is_ignored() -> None:
    # A flag that became derived ignores the value it had stored as a configurable flag.
    assert _ConfigWithDerivedFlag.parse({"exp_no_ai_assistant": False}).exp_no_ai_assistant


def test_unknown_flags_are_dropped() -> None:
    assert FlagConfig.parse({"exp_gone": True}) == FlagConfig()


def test_missing_file_switches_all_flags_off(tmp_path: Path) -> None:
    assert read(tmp_path / CONFIG_FILENAME) == FlagConfig()


@pytest.mark.parametrize("content", ["{", "[]", "null"])
def test_broken_file_switches_all_flags_off(tmp_path: Path, content: str) -> None:
    (path := tmp_path / CONFIG_FILENAME).write_text(content)

    assert read(path) == FlagConfig()


def test_all_declared_flags_are_written(tmp_path: Path) -> None:
    write(FlagConfig(), path := tmp_path / CONFIG_FILENAME)

    assert set(json.loads(path.read_text())) == flag_names()


def test_derived_flags_are_not_written(tmp_path: Path) -> None:
    write(_ConfigWithDerivedFlag(), path := tmp_path / CONFIG_FILENAME)

    assert set(json.loads(path.read_text())) == flag_names()


@pytest.mark.parametrize("value", [True, False])
def test_written_flags_are_read_back(tmp_path: Path, value: bool) -> None:
    write(_all(value), path := tmp_path / CONFIG_FILENAME)

    assert read(path) == _all(value)


def test_stored_names_include_undeclared_ones(tmp_path: Path) -> None:
    (path := tmp_path / CONFIG_FILENAME).write_text('{"exp_gone": true, "exp_ai_assistant": false}')

    assert stored_flag_names(path) == {"exp_gone", "exp_ai_assistant"}


@pytest.mark.parametrize("content", [None, "{", "[]"])
def test_a_missing_or_broken_file_stores_no_names(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / CONFIG_FILENAME).write_text(content)

    assert stored_flag_names(tmp_path / CONFIG_FILENAME) == frozenset()
