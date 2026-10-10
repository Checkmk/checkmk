#!/usr/bin/env python3
# Copyright (C) 2021 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import logging
from collections.abc import Iterator
from typing import override

import pytest
from pytest_mock import MockerFixture

import cmk.utils.paths
from cmk.ccc.site import SiteId
from cmk.ccc.version import Edition
from cmk.gui.watolib.pending_changes import PendingChangesStore
from cmk.gui.watolib.site_changes import ChangeSpec
from cmk.plugins.update_config_test.update_config import actions as test_actions
from cmk.update_config import main
from cmk.update_config.internal import ExpiryVersion, UpdateAction


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def ensure_logging_framework_not_altered() -> Iterator[None]:
    logger = logging.getLogger()
    before_handlers = list(logger.handlers)
    yield
    logger.handlers = before_handlers


def test_parse_arguments_defaults() -> None:
    default_args = main._parse_arguments([])  # noqa: SLF001
    assert not default_args.debug
    assert not default_args.verbose


@pytest.mark.parametrize(
    ["v_level"],
    [(v_level,) for v_level in range(4)],
)
def test_parse_arguments_verbose(v_level: int) -> None:
    assert main._parse_arguments(["-v"] * v_level).verbose == v_level  # noqa: SLF001


def test_parse_arguments_debug() -> None:
    assert main._parse_arguments(["--debug"]).debug is True  # noqa: SLF001


@pytest.mark.usefixtures("tmp_path")
def test_main_calls_config_updater(monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture) -> None:
    packages_dir = cmk.utils.paths.var_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cmk.utils.paths, "installed_packages_dir", packages_dir)
    mock_config_checker_call = mocker.patch.object(
        main,
        "check_config",
        return_value=False,
    )
    mock_config_udpater_call = mocker.patch.object(
        main,
        "update_config",
        return_value=False,
    )
    assert not main.main([], ensure_site_is_stopped_callback=lambda _: None)
    mock_config_checker_call.assert_called_once()
    mock_config_udpater_call.assert_called_once()


class MockUpdateAction(UpdateAction):
    def __init__(self, name: str, title: str, sort_index: int) -> None:
        super().__init__(
            name=name, title=title, sort_index=sort_index, expiry_version=ExpiryVersion.NEVER
        )
        self.calls = 0

    @override
    def __call__(self, logger: logging.Logger, *, debug: bool) -> None:
        self.calls += 1


def test_config_updater_executes_plugins(
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    packages_dir = cmk.utils.paths.var_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cmk.utils.paths, "installed_packages_dir", packages_dir)
    mock_plugin = MockUpdateAction(name="test", title="Test Title", sort_index=4)
    mocker.patch.object(
        main, "load_actions", return_value=main.Actions(pre_update=[], update=[mock_plugin])
    )
    mocker.patch.object(main, "_initialize_base_environment")

    assert not main.main(["-v"], ensure_site_is_stopped_callback=lambda _: None)

    output = capsys.readouterr()
    assert output.err == ""
    assert "01/01 Test Title..." in output.out
    assert output.out.endswith("Done (success)\n")

    assert mock_plugin.calls == 1


def test_load_actions(test_edition: Edition) -> None:
    assert tuple(main.load_actions(test_edition, logging.getLogger(), debug=True).update)


def test_load_actions_dispatches_actions_by_kind(test_edition: Edition) -> None:
    actions = main.load_actions(test_edition, logging.getLogger(), debug=True)

    assert test_actions.pre_update_action_update_config_test in actions.pre_update
    assert test_actions.update_action_update_config_test_late in actions.update


def test_load_actions_orders_by_sort_index(test_edition: Edition) -> None:
    early = test_actions.update_action_update_config_test_b
    late = test_actions.update_action_update_config_test_late

    actions = main.load_actions(test_edition, logging.getLogger(), debug=True)

    assert [a for a in actions.update if a in (early, late)] == [early, late]


def test_load_actions_orders_ties_by_name(test_edition: Edition) -> None:
    a = test_actions.update_action_update_config_test_a
    b = test_actions.update_action_update_config_test_b

    actions = main.load_actions(test_edition, logging.getLogger(), debug=True)

    assert [x for x in actions.update if x in (a, b)] == [a, b]


class _WritesPendingChange(UpdateAction):
    @override
    def __call__(self, logger: logging.Logger, *, debug: bool) -> None:
        PendingChangesStore().append(
            SiteId("NO_SITE"),
            ChangeSpec(
                {
                    "id": "test-id",
                    "action_name": "leaks-into-pending-changes",
                    "text": "",
                    "object": None,
                    "user_id": None,
                    "domains": [],
                    "time": 0.0,
                    "force_sync": None,
                    "force_restart": None,
                    "force_apache_reload": False,
                    "domain_settings": {},
                    "prevent_discard_changes": False,
                    "diff_text": None,
                }
            ),
        )


def test_forbid_pending_change_writes_raises_on_accidental_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Actions that record pending changes must fail loudly."""
    packages_dir = cmk.utils.paths.var_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cmk.utils.paths, "installed_packages_dir", packages_dir)
    monkeypatch.setattr(main, "_initialize_base_environment", lambda **_kw: None)

    # The leaky action defaults to continue_on_failure=True, so without a hard failure the write
    # would only be logged and swallowed. It must fail hard even without --debug.
    with pytest.raises(main.ForbiddenPendingChangeWriteError, match="NoopPendingChangesStore"):
        main.update_config(
            [
                _WritesPendingChange(
                    name="leaky",
                    title="Leaky action",
                    sort_index=4,
                    expiry_version=ExpiryVersion.NEVER,
                )
            ],
            logging.getLogger(),
            debug=False,
        )
