#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

pytest_plugins = ["pytester"]


def test_xfail_marks_are_strict(pytestconfig: pytest.Config) -> None:
    assert pytestconfig.getini("xfail_strict") is True


def test_the_option_of_pytest_asyncio_doesnt_warn_without_it(
    pytestconfig: pytest.Config, pytester: pytest.Pytester
) -> None:
    # This target has no pytest-asyncio, so pytest doesn't know the option.
    with pytest.raises(ValueError, match="unknown configuration value"):
        pytestconfig.getini("asyncio_default_fixture_loop_scope")
    assert pytestconfig.inipath is not None
    pytester.makepyprojecttoml(pytestconfig.inipath.read_text())
    test_file = pytester.makepyfile("def test_nothing() -> None:\n    pass\n")

    result = pytester.runpytest(test_file)

    result.assert_outcomes(passed=1)
    assert "asyncio_default_fixture_loop_scope" not in result.stdout.str()
