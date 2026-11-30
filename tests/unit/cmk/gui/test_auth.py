#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from base64 import b64encode
from collections.abc import Iterator
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from typing import cast
from unittest.mock import patch

import flask
import pytest

from cmk.ccc.user import UserId
from cmk.gui.auth import _check_internal_token
from cmk.gui.config import Config
from cmk.gui.ldap_integration.ldap_connector import LDAPUserConnector
from cmk.gui.logged_in import LoggedInNobody, LoggedInUser
from cmk.gui.pseudo_users import SiteInternalPseudoUser
from cmk.gui.session import session
from cmk.gui.user_connection_config_types import LDAPUserConnectionConfig
from cmk.gui.userdb import LoginTimeoutStore
from cmk.gui.userdb._login_timeout import USER_ATTEMPT_LIMIT
from cmk.utils.local_secrets import SiteInternalSecret
from tests.testlib.unit.fake_site import LoggedSecurityEvent
from tests.testlib.unit.gui.users import create_and_destroy_user
from tests.testlib.unit.gui.web_test_app import SetConfig

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects


def _basic_auth(username: str, password: str) -> str:
    return "Basic " + b64encode(f"{username}:{password}".encode()).decode()


def test_check_internal_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mocked_secret_path = tmp_path / "siteinternal.secret"
    mocked_secret_path.write_bytes(b"unittestsecret")
    monkeypatch.setattr(SiteInternalSecret, "path", mocked_secret_path)

    class _RequestMock:
        environ: dict[str, str] = {}

    with patch("cmk.gui.auth.request", _RequestMock()) as request:
        assert _check_internal_token(config := Config()) is None

        request.environ["HTTP_AUTHORIZATION"] = "Zm9v"  # foo
        assert _check_internal_token(config) is None

        request.environ["HTTP_AUTHORIZATION"] = "InternalToken foo"  # invalid base64
        assert _check_internal_token(config) is None

        request.environ["HTTP_AUTHORIZATION"] = "InternalToken Zm9v"
        assert _check_internal_token(config) is None

        request.environ["HTTP_AUTHORIZATION"] = (
            "InternalToken dW5pdHRlc3RzZWNyZXQ="  # unittestsecret
        )
        assert isinstance(_check_internal_token(config), SiteInternalPseudoUser)


def test_login_with_basic_auth(with_user: tuple[UserId, str], flask_app: flask.Flask) -> None:
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": _basic_auth(*with_user)}
    ):
        assert type(session.user) is LoggedInUser
        assert session.user.id == with_user[0]


def test_login_with_bearer_token(with_user: tuple[UserId, str], flask_app: flask.Flask) -> None:
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": f"Bearer {with_user[0]} {with_user[1]}"}
    ):
        assert type(session.user) is LoggedInUser
        assert session.user.id == with_user[0]


def test_login_with_webserver(with_user: tuple[UserId, str], flask_app: flask.Flask) -> None:
    with flask_app.test_request_context(
        "/",
        method="GET",
        environ_overrides={"REMOTE_USER": with_user[0]},
    ):
        assert type(session.user) is LoggedInUser
        assert session.user.id == with_user[0]


def test_refused_basic_auth_records_the_user_and_reason_in_the_security_log(
    with_user: tuple[UserId, str],
    flask_app: flask.Flask,
    security_events: list[LoggedSecurityEvent],
) -> None:
    user_id, _password = with_user

    # Opening the request context authenticates the request
    with flask_app.test_request_context(
        "/",
        method="GET",
        headers={"Authorization": _basic_auth(user_id, "wrong-password")},
    ):
        pass

    assert (
        LoggedSecurityEvent(
            "authentication failed",
            {
                "reason": "invalid_credentials",
                "user_error": "Wrong credentials (Basic header)",
                "method": "basic_auth",
                "user": user_id,
                "remote_ip": None,
            },
        )
        in security_events
    )


def test_basic_auth_does_not_reveal_that_an_account_is_locked(
    load_config: Config, flask_app: flask.Flask
) -> None:
    with create_and_destroy_user(custom_attrs={"locked": True}, config=load_config) as (
        user_id,
        password,
    ):
        response = flask_app.test_client().get(
            "/NO_SITE/check_mk/api/1.0/version",
            headers={"Accept": "application/json", "Authorization": _basic_auth(user_id, password)},
        )

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert "locked" not in response.get_data(as_text=True).lower()


def _ldap_connection(connection_id: str, suffix: str) -> LDAPUserConnectionConfig:
    return cast(
        LDAPUserConnectionConfig,
        {"id": connection_id, "type": "ldap", "disabled": False, "suffix": suffix},
    )


@pytest.fixture(name="connections_with_duplicate_suffix")
def fixture_connections_with_duplicate_suffix(
    monkeypatch: pytest.MonkeyPatch, set_config: SetConfig
) -> Iterator[None]:
    """A broken configuration: building the second connection raises MKUserError"""
    monkeypatch.setattr(LDAPUserConnector, "connection_suffixes", {})
    with set_config(
        user_connections=[_ldap_connection("ldap_a", "corp"), _ldap_connection("ldap_b", "corp")]
    ):
        yield


def test_basic_auth_is_refused_when_a_connector_raises(
    with_user: tuple[UserId, str],
    flask_app: flask.Flask,
    connections_with_duplicate_suffix: None,
) -> None:
    user_id, _password = with_user

    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": _basic_auth(user_id, "wrong_password")}
    ):
        assert isinstance(session.user, LoggedInNobody)


def test_basic_auth_failing_in_a_connector_counts_towards_the_login_timeout(
    with_user: tuple[UserId, str],
    flask_app: flask.Flask,
    connections_with_duplicate_suffix: None,
) -> None:
    user_id, _password = with_user

    for _ in range(USER_ATTEMPT_LIMIT):
        with flask_app.test_request_context(
            "/", method="GET", headers={"Authorization": _basic_auth(user_id, "wrong_password")}
        ):
            pass

    assert LoginTimeoutStore().timeout_status(user_id, None, datetime.now())


def test_basic_auth_of_a_timed_out_user_is_refused_even_with_the_correct_password(
    with_user: tuple[UserId, str], flask_app: flask.Flask
) -> None:
    user_id, password = with_user
    for _ in range(USER_ATTEMPT_LIMIT):
        LoginTimeoutStore().record_and_get_failed_login_status(user_id, None, datetime.now())

    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": _basic_auth(user_id, password)}
    ):
        assert isinstance(session.user, LoggedInNobody)
