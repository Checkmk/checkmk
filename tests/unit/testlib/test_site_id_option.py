#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Unit tests for selecting and cleaning up the test site: SITE_ID, REUSE, CLEANUP.

The OMD sites on the host are faked, so the tests check which sites exist or run
around SiteFactory.get_test_site() instead of how mocks were called.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from tests.testlib.common.version import CMKEdition, CMKPackageInfo, CMKVersion
from tests.testlib.system.pytest_helpers.options import (
    ENV_VAR_CLEANUP,
    ENV_VAR_REUSE,
    ENV_VAR_SITE_ID,
)
from tests.testlib.system.site import Site, SiteFactory

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FakeOmdSites:
    """Stand-in for the OMD sites on the host, tracking which sites exist and run."""

    def __init__(self, *existing: str) -> None:
        self.existing: set[str] = set(existing)
        self.running: set[str] = set()
        self.automation_passwords: dict[str, int] = {}
        self.crash_reports: dict[str, set[str]] = {}
        self.reported_crashes: set[str] = set()
        self.saved_results: set[str] = set()

    def site(self, *, package: CMKPackageInfo, site_id: str, **_kwargs: object) -> MagicMock:
        """Replacement for the Site constructor, backed by this fake's state."""
        site = MagicMock(spec=Site)
        site.id = site_id
        site.version = package.version  # as Site.version: the package the site is built from
        site.exists.side_effect = lambda: site_id in self.existing
        site.create.side_effect = lambda: self.existing.add(site_id)
        site.rm.side_effect = lambda: self.existing.discard(site_id)
        site.start.side_effect = lambda: self.running.add(site_id)
        site.stop.side_effect = lambda: self.running.discard(site_id)
        site.prepare_for_tests.side_effect = lambda: self._new_automation_password(site_id)
        site.save_results.side_effect = lambda: self.saved_results.add(site_id)
        site.report_crashes.side_effect = lambda **_kwargs: self.reported_crashes.update(
            self.crash_reports.get(site_id, set())
        )
        return site

    def _new_automation_password(self, site_id: str) -> None:
        """As Site.prepare_for_tests(): every call sets a new automation password."""
        self.automation_passwords[site_id] = self.automation_passwords.get(site_id, 0) + 1


def _factory(edition: str = "pro") -> SiteFactory:
    package = CMKPackageInfo(CMKVersion("3.0.0"), CMKEdition.edition_from_text(edition))
    return SiteFactory(package=package, prefix="test_")


@contextmanager
def _test_site(factory: SiteFactory, omd: _FakeOmdSites, name: str = "central") -> Iterator[Site]:
    """Run get_test_site() against the fake OMD sites, including its teardown."""
    with (
        patch("tests.testlib.system.site.Site", side_effect=omd.site),
        factory.get_test_site_ctx(name=name) as site,
    ):
        yield site


def _clear_site_options(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (ENV_VAR_SITE_ID, ENV_VAR_REUSE, ENV_VAR_CLEANUP):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(SiteFactory, "_site_id_obj", None)


@pytest.fixture(name="no_site_id_env")
def fixture_no_site_id_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear SITE_ID, REUSE and CLEANUP; restore the factory-wide "SITE_ID in use" flag after."""
    _clear_site_options(monkeypatch)


@pytest.fixture(name="site_id_env")
def fixture_site_id_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Like no_site_id_env, plus SITE_ID=mysite."""
    _clear_site_options(monkeypatch)
    monkeypatch.setenv(ENV_VAR_SITE_ID, "mysite")


# ---------------------------------------------------------------------------
# Tests: SITE_ID
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("site_id_env")
def test_site_id_naming_a_missing_site_raises() -> None:
    omd = _FakeOmdSites()

    with (
        pytest.raises(RuntimeError, match="no OMD site named 'mysite' exists"),
        _test_site(_factory(), omd),
    ):
        pass


@pytest.mark.usefixtures("site_id_env")
def test_site_id_on_the_cloud_edition_is_not_supported() -> None:
    omd = _FakeOmdSites("mysite")

    with (
        pytest.raises(NotImplementedError, match="Cloud edition"),
        _test_site(_factory("cloud"), omd),
    ):
        pass


@pytest.mark.usefixtures("site_id_env")
def test_site_id_site_is_used_instead_of_the_requested_site() -> None:
    omd = _FakeOmdSites("mysite")

    with _test_site(_factory(), omd, name="central") as site:
        site_id = site.id

    assert site_id == "mysite"


@pytest.mark.usefixtures("site_id_env")
def test_stopped_site_id_site_is_started() -> None:
    omd = _FakeOmdSites("mysite")

    with _test_site(_factory(), omd):
        running_during_tests = set(omd.running)

    assert "mysite" in running_during_tests


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({}, id="default"),
        pytest.param({ENV_VAR_CLEANUP: "1"}, id="CLEANUP=1"),
    ],
)
@pytest.mark.usefixtures("site_id_env")
def test_site_id_site_survives_the_run(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    omd = _FakeOmdSites("mysite")

    with _test_site(_factory(), omd):
        pass

    assert "mysite" in omd.existing


@pytest.mark.usefixtures("site_id_env")
def test_additional_site_request_gets_the_site_id_site() -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with _test_site(factory, omd), _test_site(factory, omd, name="test_mkbup") as additional:
        additional_site_id = additional.id

    assert additional_site_id == "mysite"


@pytest.mark.usefixtures("site_id_env")
def test_additional_site_request_logs_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with (
        caplog.at_level(logging.WARNING, logger="tests.testlib.system.site"),
        _test_site(factory, omd),
        _test_site(factory, omd, name="test_mkbup"),
    ):
        pass

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("test_mkbup" in message for message in warnings), warnings


@pytest.mark.parametrize(
    "additional_factory",
    [
        pytest.param(lambda first: first, id="same factory"),
        pytest.param(lambda _first: _factory(), id="another factory"),
    ],
)
@pytest.mark.usefixtures("site_id_env")
def test_additional_site_request_keeps_the_automation_password(
    additional_factory: Callable[[SiteFactory], SiteFactory],
) -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with _test_site(factory, omd):
        password_before = omd.automation_passwords["mysite"]
        with _test_site(additional_factory(factory), omd, name="test_mkbup"):
            pass
        password_after = omd.automation_passwords["mysite"]

    assert password_after == password_before


@pytest.mark.usefixtures("site_id_env")
def test_additional_site_request_saves_results_when_it_ends() -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with _test_site(factory, omd):
        with _test_site(factory, omd, name="test_mkbup"):
            pass
        saved_before_first_request_ends = set(omd.saved_results)

    assert saved_before_first_request_ends == {"mysite"}


@pytest.mark.usefixtures("site_id_env")
def test_additional_site_request_reports_crashes_when_it_ends() -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with _test_site(factory, omd):
        with _test_site(factory, omd, name="test_mkbup"):
            omd.crash_reports["mysite"] = {"crash-1"}
        reported_before_first_request_ends = set(omd.reported_crashes)

    assert reported_before_first_request_ends == {"crash-1"}


@pytest.mark.usefixtures("site_id_env")
def test_site_id_site_keeps_running_when_an_additional_site_request_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_VAR_CLEANUP, "1")
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with _test_site(factory, omd):
        with _test_site(factory, omd, name="test_mkbup"):
            pass
        running_before_first_request_ends = set(omd.running)

    assert "mysite" in running_before_first_request_ends


@pytest.mark.usefixtures("site_id_env")
def test_first_site_request_logs_no_warning(caplog: pytest.LogCaptureFixture) -> None:
    omd = _FakeOmdSites("mysite")

    with (
        caplog.at_level(logging.WARNING, logger="tests.testlib.system.site"),
        _test_site(_factory(), omd),
    ):
        pass

    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.usefixtures("site_id_env")
def test_distributed_setup_is_rejected_while_site_id_site_is_in_use() -> None:
    omd = _FakeOmdSites("mysite")
    factory = _factory()

    with (
        _test_site(factory, omd) as central,
        pytest.raises(NotImplementedError, match="distributed"),
        factory.connected_remote_site("remote", central),
    ):
        pass


# ---------------------------------------------------------------------------
# Tests: REUSE / CLEANUP without SITE_ID
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_site_id_env")
def test_site_created_for_the_run_is_removed_afterwards() -> None:
    omd = _FakeOmdSites()

    with _test_site(_factory(), omd) as site:
        site_id = site.id
        existed_during_run = site_id in omd.existing

    assert existed_during_run
    assert site_id not in omd.existing


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"CLEANUP": "0"}, id="CLEANUP=0"),
        pytest.param({"REUSE": "1"}, id="REUSE=1"),
        pytest.param({"REUSE": "1", "CLEANUP": "1"}, id="REUSE=1-CLEANUP=1"),
    ],
)
@pytest.mark.usefixtures("no_site_id_env")
def test_site_is_kept_after_the_run_when_reused_or_cleanup_disabled(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    omd = _FakeOmdSites()

    with _test_site(_factory(), omd) as site:
        site_id = site.id

    assert site_id in omd.existing
