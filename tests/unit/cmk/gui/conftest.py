#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

# mypy: disable-error-code="explicit-any"


import typing
from collections.abc import Iterator, Mapping
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from werkzeug.test import create_environ

import cmk.gui.watolib.password_store
import cmk.utils.paths
from cmk.ccc.hostaddress import HostName
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.gui import hooks, http, login
from cmk.gui.config import Config
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.hosts_and_folders import FolderTree, make_folder_tree
from cmk.livestatus_client.testing import mock_livestatus_communication, MockLiveStatusConnection
from cmk.utils.redis import disable_redis
from tests.testlib.unit.gui.common_fixtures import (
    create_aut_user_auth_wsgi_app,
    create_flask_app,
    create_test_hosts,
    create_wsgi_app,
    inline_background_jobs_patches,
    make_default_config,
    patch_theme_context,
    perform_gui_cleanup_after_test,
    perform_load_plugins,
    RemoteAutomation,
    reuse_request_config,
    run_background_jobs_in_threads,
    set_config_context,
    suppress_remote_automation_calls_patches,
    validate_background_job_annotation,
)
from tests.testlib.unit.gui.distributed_setup import running_on_a_remote_site
from tests.testlib.unit.gui.users import create_and_destroy_user
from tests.testlib.unit.gui.web_test_app import (
    SetConfig,
    WebTestAppForCMK,
    WebTestAppRequestHandler,
)
from tests.testlib.unit.rest_api_client import ClientRegistry, get_client_registry

# The shared test bodies assert on behalf of the tests that call them and are imported
# by the test modules of every edition, so they need the rewrite the test modules get.
pytest.register_assert_rewrite("tests.unit.cmk.gui.helpers")


@pytest.fixture
def mock_password_file_regeneration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cmk.gui.watolib.password_store,
        cmk.gui.watolib.password_store.update_passwords_merged_file.__name__,
        lambda: None,
    )


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def deactivate_redis(request: pytest.FixtureRequest) -> Iterator[None]:
    """Disable redis for all GUI unit tests by default

    The flask_app fixture patches the redis client with a reachable fakeredis
    instance. This makes the FolderTree pick its redis-backed folder cache,
    which lets e.g. the hosts_and_folders code build its folder caches from disk over and
    over again in each test, slowing down the tests significantly without any
    functional benefit.

    Tests that really want to exercise redis code paths (against fakeredis)
    can request the allow_redis fixture.
    """
    if "allow_redis" in request.fixturenames:
        yield
        return
    with disable_redis():
        yield


@pytest.fixture()
def allow_redis() -> None:
    """Opt-out of the deactivate_redis fixture (see there)"""


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def disable_automation_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("_CMK_AUTOMATIONS_FORCE_CLI_INTERFACE", "1")


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def execute_background_jobs_without_job_scheduler() -> Iterator[None]:
    yield from run_background_jobs_in_threads()


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def gui_cleanup_after_test(
    mocker: MockerFixture,
) -> Iterator[None]:
    yield from perform_gui_cleanup_after_test(mocker)


@pytest.fixture()
def patch_theme() -> Iterator[None]:
    yield from patch_theme_context()


@pytest.fixture()
def request_context(flask_app: Flask) -> Iterator[None]:
    """Empty fixture. Invokes usage of `flask_app` fixture."""
    yield


@pytest.fixture(name="mock_livestatus")
def fixture_mock_livestatus() -> Iterator[MockLiveStatusConnection]:
    """UI specific override of the global mock_livestatus fixture"""
    with (
        mock_livestatus_communication() as mock_live,
        patch(
            "cmk.gui.sites._get_enabled_and_disabled_sites",
            new=mock_live.enabled_and_disabled_sites,
        ),
    ):
        yield mock_live


@pytest.fixture()
def load_config(request_context: None) -> Iterator[Config]:
    """The request's config, as loaded when `request_context` was pushed."""
    yield from reuse_request_config()


@pytest.fixture(name="set_config")
def set_config_fixture() -> SetConfig:
    return set_config_context


@pytest.fixture(name="remote_site")
def fixture_remote_site() -> Iterator[None]:
    with running_on_a_remote_site():
        yield


@pytest.fixture(scope="session", autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def load_plugins(test_edition: Edition) -> None:
    perform_load_plugins(test_edition)


@pytest.fixture()
def ui_context(load_plugins: None, load_config: Config) -> Iterator[None]:
    """Some helper fixture to provide a initialized UI context to tests outside of tests/unit/cmk/gui"""
    yield


@pytest.fixture()
def with_user(load_config: Config) -> Iterator[tuple[UserId, str]]:
    with create_and_destroy_user(automation=False, role="user", config=load_config) as user:
        yield user


@pytest.fixture()
def with_user_login(load_config: Config, with_user: tuple[UserId, str]) -> Iterator[UserId]:
    user_id = UserId(with_user[0])
    with login.TransactionIdContext(
        user_id,
        UserPermissions(
            load_config.roles,
            all_permissions(),
            {user_id: ["user"]},
            [],
        ),
    ):
        yield user_id


@pytest.fixture(name="user_without_permissions")
def fixture_user_without_permissions(load_config: Config) -> Iterator[UserId]:
    with create_and_destroy_user(
        automation=False, role="no_permissions", config=load_config
    ) as created:
        user_id = created[0]
        with login.TransactionIdContext(
            user_id,
            UserPermissions(
                load_config.roles,
                all_permissions(),
                {user_id: ["no_permissions"]},
                [],
            ),
        ):
            yield user_id


@pytest.fixture()
def with_admin(load_config: Config) -> Iterator[tuple[UserId, str]]:
    with create_and_destroy_user(automation=False, role="admin", config=load_config) as user:
        yield user


@pytest.fixture()
def with_admin_login(load_config: Config, with_admin: tuple[UserId, str]) -> Iterator[UserId]:
    user_id = with_admin[0]
    with login.TransactionIdContext(
        user_id,
        UserPermissions(
            load_config.roles,
            all_permissions(),
            {user_id: ["admin"]},
            [],
        ),
    ):
        yield user_id


@pytest.fixture()
def suppress_remote_automation_calls(mocker: MagicMock) -> Iterator[RemoteAutomation]:
    yield suppress_remote_automation_calls_patches(mocker)


@pytest.fixture()
def inline_background_jobs(mocker: MockerFixture) -> None:
    inline_background_jobs_patches(mocker)


@pytest.fixture()
def allow_background_jobs() -> None:
    """Prevents the fail_on_unannotated_background_job_start fixture from raising an error"""
    return


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def fail_on_unannotated_background_job_start(
    request: pytest.FixtureRequest, mocker: MockerFixture
) -> None:
    validate_background_job_annotation(request, mocker)


@pytest.fixture(name="suppress_bake_agents_in_background")
def fixture_suppress_bake_agents_in_background(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "cmk.gui.watolib.bakery.try_bake_agents_for_hosts",
        side_effect=lambda *args, **kw: None,  # noqa: ARG005
    )


@pytest.fixture()
def with_automation_user(load_config: Config) -> Iterator[tuple[UserId, str]]:
    with create_and_destroy_user(automation=True, role="admin", config=load_config) as user:
        yield user


@pytest.fixture()
def with_automation_user_not_admin(load_config: Config) -> Iterator[tuple[UserId, str]]:
    with create_and_destroy_user(automation=True, role="user", config=load_config) as user:
        yield user


@pytest.fixture()
def with_automation_user_guest(load_config: Config) -> Iterator[tuple[UserId, str]]:
    with create_and_destroy_user(automation=True, role="guest", config=load_config) as user:
        yield user


@pytest.fixture()
def auth_request(with_user: tuple[UserId, str]) -> typing.Generator[http.Request]:
    # NOTE:
    # REMOTE_USER will be omitted by `flask_app.test_client()` if only passed via an
    # environment dict. When however a Request is passed in, the environment of the Request will
    # not be touched.
    user_id, _ = with_user
    yield http.Request({**create_environ(path="/NO_SITE/"), "REMOTE_USER": str(user_id)})


@pytest.fixture()
def wsgi_app(flask_app: Flask) -> Iterator[WebTestAppForCMK]:
    yield from create_wsgi_app(flask_app)


@pytest.fixture()
def logged_in_wsgi_app(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> WebTestAppForCMK:
    _ = wsgi_app.login(with_user[0], with_user[1])
    return wsgi_app


@pytest.fixture()
def logged_in_admin_wsgi_app(
    wsgi_app: WebTestAppForCMK, with_admin: tuple[UserId, str]
) -> WebTestAppForCMK:
    _ = wsgi_app.login(with_admin[0], with_admin[1])
    return wsgi_app


@pytest.fixture()
def aut_user_auth_wsgi_app(
    wsgi_app: WebTestAppForCMK,
    with_automation_user: tuple[UserId, str],
) -> WebTestAppForCMK:
    return create_aut_user_auth_wsgi_app(wsgi_app, with_automation_user)


@pytest.fixture(name="config")
def fixture_config() -> Config:
    """The default GUI config. Modules that need another config override this fixture."""
    return make_default_config()


@pytest.fixture(name="tree")
def fixture_tree(config: Config) -> Iterator[FolderTree]:
    """A folder tree built from the config fixture, with its root folder created on disk."""
    with disable_redis():
        tree = make_folder_tree(config)
        Path(tree.get_root_dir()).mkdir(parents=True, exist_ok=True)
        yield tree


@pytest.fixture(name="saved_folders")
def fixture_saved_folders() -> Iterator[list[frozenset[HostName]]]:
    """One entry per "hosts.mk" written: the hosts of that folder and of its subfolders."""
    saved: list[frozenset[HostName]] = []

    def record(hosts: Mapping[HostName, object]) -> None:
        saved.append(frozenset(hosts))

    hooks.register_builtin("hosts-changed", record)
    yield saved
    hooks.unregister("hosts-changed", record)


@pytest.fixture()
def with_host(
    request_context: None,
    with_admin_login: UserId,
) -> Iterator[list[HostName]]:
    yield from create_test_hosts()


@pytest.fixture()
def flask_app(
    patch_omd_site: None,
    use_fakeredis_client: None,
    load_plugins: None,
) -> Iterator[Flask]:
    yield from create_flask_app()


@pytest.fixture(name="base_without_version")
def fixture_base_without_version() -> str:
    return "/NO_SITE/check_mk/api"


@pytest.fixture(name="base")
def fixture_base(base_without_version: str) -> str:
    return f"{base_without_version}/1.0"


@pytest.fixture()
def clients(aut_user_auth_wsgi_app: WebTestAppForCMK, base_without_version: str) -> ClientRegistry:
    return get_client_registry(
        WebTestAppRequestHandler(aut_user_auth_wsgi_app), base_without_version
    )


@pytest.fixture(name="icon_files")
def fixture_icon_files() -> None:
    """The built-in icons a theme ships and one icon uploaded to the site."""
    theme_images = cmk.utils.paths.web_dir / "htdocs/themes/facelift/images"
    theme_images.mkdir(parents=True, exist_ok=True)
    for name in ("missing", "wiki"):
        (theme_images / f"icon_{name}.svg").write_text("<svg/>")
    uploaded = cmk.utils.paths.local_web_dir / "htdocs/images/icons"
    uploaded.mkdir(parents=True, exist_ok=True)
    (uploaded / "logo.png").write_bytes(b"")
