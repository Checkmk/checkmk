#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.version import ReleaseType
from tests.testlib.common.repo import current_next_version, sandbox_version_identifier
from tests.testlib.common.version import CMKVersion


@pytest.mark.parametrize(
    "version_spec, expected",
    [
        pytest.param("2.5.0p17", "2.5.0", id="old-scheme patch release"),
        pytest.param("2.5.0-2026.11.26", "2.5.0", id="old-scheme daily"),
        pytest.param("3.0.0", "3.0.0", id="first semver release"),
        pytest.param("3.0.5", "3.0.0", id="semver patch release"),
        pytest.param("3.0.5-rc.2", "3.0.0", id="semver release candidate"),
        pytest.param("3.0.6-daily.20261126", "3.0.0", id="semver daily"),
        pytest.param("3.0.0-beta.2", "3.0.0", id="semver beta"),
        pytest.param("3.0.0-beta.2.rc.1", "3.0.0", id="semver beta release candidate"),
        pytest.param("3.0.0-beta.2.daily.20261126", "3.0.0", id="semver beta daily"),
    ],
)
def test_semantic_is_the_branch_base(version_spec: str, expected: str) -> None:
    assert CMKVersion(version_spec, branch="master", branch_version="3.0.0").semantic == expected


def test_semantic_falls_back_to_branch_version_for_master_daily_without_base() -> None:
    assert CMKVersion("2026.11.26", branch="master", branch_version="3.0.0").semantic == "3.0.0"


@pytest.mark.parametrize(
    "branch, expected",
    [
        pytest.param("sandbox/tb/foo", "tb-foo", id="slashes"),
        pytest.param("sandbox-tb-foo_1.2", "tb-foo-1-2", id="dots and underscores"),
        pytest.param("sandbox", "sandbox", id="bare sandbox"),
    ],
)
def test_sandbox_version_identifier_is_a_semver_prerelease_identifier(
    branch: str, expected: str
) -> None:
    assert sandbox_version_identifier(branch) == expected


@pytest.mark.parametrize(
    "version_spec",
    [
        pytest.param("3.0.1-rc.2", id="release candidate"),
        pytest.param("3.0.0-beta.1.rc.2", id="beta release candidate"),
    ],
)
def test_release_candidate_with_dot_is_detected(version_spec: str) -> None:
    assert CMKVersion(version_spec, branch="master", branch_version="3.0.0").is_release_candidate()


@pytest.mark.parametrize(
    "branch",
    [
        pytest.param("master", id="daily"),
        pytest.param("sandbox/tb/foo", id="sandbox daily"),
    ],
)
def test_daily_spec_is_a_daily_of_the_next_version(branch: str) -> None:
    """VERSION of defines.make may be a beta (3.0.0-beta.2) or a release (3.0.2)"""
    version = CMKVersion(CMKVersion.DAILY, branch=branch, branch_version="3.0.0")

    assert version.version_data.release.release_type is ReleaseType.daily
    assert version.version.startswith(current_next_version())
