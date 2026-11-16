#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

# mypy: disable-error-code="comparison-overlap"


import json
import re
import time
from ast import literal_eval
from collections.abc import Callable, Generator, Iterator
from datetime import datetime, timedelta, UTC
from html import unescape
from http import HTTPStatus
from http.cookies import SimpleCookie
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import flask
import pytest
import time_machine
from werkzeug.test import create_environ

from cmk.ccc.user import UserId
from cmk.gui import auth, http, login
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKInsufficientScope
from cmk.gui.http import request
from cmk.gui.logged_in import LoggedInNobody, LoggedInUser, user
from cmk.gui.oauth.store.client_store import get_client_store
from cmk.gui.oauth.token.token_store import get_token_store
from cmk.gui.scopes import DEFAULT_SCOPE, ScopeId
from cmk.gui.session import session
from cmk.gui.type_defs import (
    SessionState,
    SessionStateMachine,
    TwoFactorCredentials,
    UserSpec,
    WebAuthnCredential,
)
from cmk.gui.userdb import is_two_factor_login_enabled
from cmk.gui.userdb._login_timeout import USER_ATTEMPT_LIMIT
from cmk.gui.userdb.session import (
    auth_cookie_name,
    auth_cookie_value,
    generate_auth_hash,
    load_session_infos,
)
from cmk.gui.userdb.store import load_custom_attr, save_custom_attr, save_two_factor_credentials
from cmk.gui.utils.misc import saveint
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.wsgi.app import application_and_request_context
from tests.testlib.unit.fake_site import LoggedSecurityEvent
from tests.testlib.unit.gui.users import create_and_destroy_user
from tests.testlib.unit.gui.web_test_app import SetConfig, WebTestAppForCMK


# copied from testlib.
# NOTE: you should not need this function in a unit test.
def wait_until(
    condition: Callable[[], bool],
    timeout: float = 1,
    interval: float = 0.1,
    condition_name: str = "",
) -> None:
    """Waits until a given condition is met (or timeout was reached -> TimeoutError).

    Args:
        condition (Callable[[], bool]): condition to be met. Will be called repeatedly until true.
        timeout (float, optional): Timeout in seconds. Defaults to 1.
        interval (float, optional): Time to wait (sleep) between checks. Defaults to 0.1.
        condition_name (str, optional): Name of the condition. Used for logging.

    Raises:
        TimeoutError: If the condition was not met within the given timeout.
    """
    condition_name = condition_name or repr(condition)

    start = now = time.time()
    while now - start <= timeout:
        if condition():
            return
        time.sleep(interval)
        now = time.time()

    error_message = f"Timeout waiting for '{condition_name}' to finish (Timeout: {timeout} sec)"
    raise TimeoutError(error_message)


@pytest.fixture(name="user_id")
def fixture_user_id(with_user: tuple[UserId, str]) -> UserId:
    return with_user[0]


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_two_factor_redirect(wsgi_app: WebTestAppForCMK) -> None:
    auth_struct: WebAuthnCredential = {
        "credential_id": "Yaddayadda!",
        "registered_at": 0,
        "alias": "Yaddayadda!",
        "credential_data": b"",
    }
    custom_attrs: UserSpec = {
        "two_factor_credentials": {
            "webauthn_credentials": {"foo": auth_struct},
            "backup_codes": [],
            "totp_credentials": {},
        },
    }
    with create_and_destroy_user(custom_attrs=custom_attrs, config=active_config) as user_tuple:
        resp = wsgi_app.login(user_tuple[0], user_tuple[1])
        assert resp.status_code == HTTPStatus.FOUND
        assert resp.location.startswith("user_login_two_factor.py")


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_forced_password_change(wsgi_app: WebTestAppForCMK) -> None:
    custom_attrs: UserSpec = {
        "enforce_pw_change": True,
    }
    with create_and_destroy_user(custom_attrs=custom_attrs, config=active_config) as user_tuple:
        resp = wsgi_app.login(user_tuple[0], user_tuple[1])
        assert resp.status_code == HTTPStatus.FOUND
        assert resp.location.startswith("user_change_pw.py")


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_two_factor_has_precedence_over_password_change(wsgi_app: WebTestAppForCMK) -> None:
    auth_struct: WebAuthnCredential = {
        "credential_id": "Yaddayadda!",
        "registered_at": 0,
        "alias": "Yaddayadda!",
        "credential_data": b"",
    }
    custom_attrs: UserSpec = {
        "enforce_pw_change": True,
        "two_factor_credentials": {
            "webauthn_credentials": {"foo": auth_struct},
            "backup_codes": [],
            "totp_credentials": {},
        },
    }
    with create_and_destroy_user(custom_attrs=custom_attrs, config=active_config) as user_tuple:
        resp = wsgi_app.login(user_tuple[0], user_tuple[1])
        assert resp.status_code == HTTPStatus.FOUND
        assert resp.location.startswith("user_login_two_factor.py")


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_with_a_wrong_password_stays_on_the_login_page(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> None:
    resp = wsgi_app.post(
        "/NO_SITE/check_mk/login.py",
        params={"_login": 1, "_username": with_user[0], "_password": "wrong"},
        status=HTTPStatus.OK,
    )

    assert "Incorrect username or password. Please try again." in resp.text


_USERS: dict[str, UserSpec] = {
    "plain": {},
    "with_second_factor": {
        "two_factor_credentials": {
            "webauthn_credentials": {
                "foo": {
                    "credential_id": "Yaddayadda!",
                    "registered_at": 0,
                    "alias": "Yaddayadda!",
                    "credential_data": b"",
                }
            },
            "backup_codes": [],
            "totp_credentials": {},
        },
    },
    "with_password_change": {"enforce_pw_change": True},
}


@pytest.mark.parametrize(
    "user, require_two_factor, session_state, next_page",
    [
        pytest.param("plain", False, "logged_in", "/NO_SITE/check_mk/", id="logged-in"),
        pytest.param(
            "with_second_factor",
            False,
            "second_factor_auth_needed",
            "user_login_two_factor.py",
            id="second-factor",
        ),
        pytest.param(
            "plain",
            True,
            "second_factor_setup_needed",
            "user_two_factor_enforce.py",
            id="2fa-setup",
        ),
        pytest.param(
            "with_password_change",
            False,
            "password_change_needed",
            "user_change_pw.py",
            id="password-change",
        ),
    ],
)
@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_redirects_to_the_page_of_the_session_state_it_stores(
    wsgi_app: WebTestAppForCMK,
    set_config: SetConfig,
    user: str,
    require_two_factor: bool,
    session_state: SessionState,
    next_page: str,
) -> None:
    with (
        set_config(require_two_factor_all_users=require_two_factor),
        create_and_destroy_user(custom_attrs=_USERS[user], config=active_config) as user_tuple,
    ):
        resp = wsgi_app.login(user_tuple[0], user_tuple[1])
        stored_states = [info.session_state for info in load_session_infos(user_tuple[0]).values()]

    assert (resp.location.partition("?")[0], stored_states) == (next_page, [session_state])


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_with_two_factor_enforced_marks_the_session_as_requiring_it(
    wsgi_app: WebTestAppForCMK, set_config: SetConfig
) -> None:
    with (
        set_config(require_two_factor_all_users=True),
        create_and_destroy_user(config=active_config) as user_tuple,
    ):
        wsgi_app.login(user_tuple[0], user_tuple[1])
        sessions = load_session_infos(user_tuple[0]).values()

    assert [info.two_factor_required for info in sessions] == [True]


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_with_a_wrong_password_stores_no_session(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> None:
    wsgi_app.post(
        "/NO_SITE/check_mk/login.py",
        params={"_login": 1, "_username": with_user[0], "_password": "wrong"},
        status=HTTPStatus.OK,
    )

    assert load_session_infos(with_user[0]) == {}


def _login_page_data(page_html: str) -> dict[str, object]:
    match = re.search(r'<cmk-login-page data="([^"]*)"', page_html)
    assert match is not None
    data: dict[str, object] = json.loads(unescape(match.group(1)))
    return data


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_page_without_an_error_hands_no_error_to_the_form(
    wsgi_app: WebTestAppForCMK,
) -> None:
    resp = wsgi_app.get("/NO_SITE/check_mk/login.py", status=HTTPStatus.OK)

    assert "error" not in _login_page_data(resp.text)


def _json_login(
    wsgi_app: WebTestAppForCMK, username: str, password: str, origtarget: str | None = None
) -> dict[str, object]:
    params: dict[str, str | int] = {
        "_login": 1,
        "_username": username,
        "_password": password,
        "_response": "json",
    }
    if origtarget is not None:
        params["_origtarget"] = origtarget
    resp = wsgi_app.post("/NO_SITE/check_mk/login.py", params=params, status=HTTPStatus.OK)
    assert resp.content_type == "application/json"
    result: dict[str, object] = resp.json
    return result


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_json_login_tells_the_reason_of_a_rejection(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> None:
    assert _json_login(wsgi_app, with_user[0], "wrong") == {
        "status": "rejected",
        "message": "Incorrect username or password. Please try again.",
    }


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_json_login_logs_in(wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]) -> None:
    assert _json_login(wsgi_app, with_user[0], with_user[1])["status"] == "logged_in"


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_json_login_continues_to_the_page_the_user_wanted(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> None:
    result = _json_login(wsgi_app, with_user[0], with_user[1], origtarget="bookmark_lists.py")

    assert result["redirect_url"] == "bookmark_lists.py"


@pytest.mark.usefixtures("mock_livestatus", "patch_theme")
def test_a_page_opened_without_session_leads_to_the_login_for_that_page(
    wsgi_app: WebTestAppForCMK,
) -> None:
    response = wsgi_app.get("/NO_SITE/check_mk/bookmark_lists.py")

    login_url = urlsplit(response.location)
    assert (login_url.path, parse_qs(login_url.query)["_origtarget"]) == (
        "/NO_SITE/check_mk/login.py",
        ["index.py?start_url=bookmark_lists.py"],
    )


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_json_login_names_the_second_factors_of_the_user_logging_in(
    wsgi_app: WebTestAppForCMK,
) -> None:
    custom_attrs: UserSpec = {
        "two_factor_credentials": {
            "webauthn_credentials": {},
            "backup_codes": [],
            "totp_credentials": {
                "totp": {
                    "credential_id": "totp",
                    "secret": b"secret",
                    "version": 1,
                    "registered_at": 0,
                    "alias": "phone",
                }
            },
        },
    }
    with create_and_destroy_user(custom_attrs=custom_attrs, config=active_config) as user_tuple:
        result = _json_login(wsgi_app, user_tuple[0], user_tuple[1])

    assert (result["status"], result["two_factor"]) == (
        "second_factor_auth_needed",
        {"totp_credentials": True, "webauthn_credentials": False, "backup_codes": False},
    )


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_json_login_hands_a_demanded_password_change_over_to_its_page(
    wsgi_app: WebTestAppForCMK,
) -> None:
    custom_attrs: UserSpec = {"enforce_pw_change": True}
    with create_and_destroy_user(custom_attrs=custom_attrs, config=active_config) as user_tuple:
        result = _json_login(wsgi_app, user_tuple[0], user_tuple[1])

    assert result["status"] == "password_change_needed"
    assert str(result["redirect_url"]).startswith("user_change_pw.py")


@pytest.mark.usefixtures("mock_livestatus", "patch_theme")
def test_login_with_cookies(wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]) -> None:
    # We will be redirected to the login page
    response = wsgi_app.get("/NO_SITE/check_mk/")
    login_page_url = response.location
    assert login_page_url.startswith("/NO_SITE/check_mk/login.py")

    # We see if we can access the login page.
    response = wsgi_app.get(login_page_url)
    assert response.status_code == HTTPStatus.OK

    # We try to log in
    response = wsgi_app.post(
        login_page_url,
        params={"_username": with_user[0], "_password": with_user[1], "_login": "Login"},
    )
    index_page = response.location
    assert index_page.endswith("index.py")  # Relative redirect to "index.py" :-( !!!
    # index.py now redirects to the user's start URL (dashboard.py by default)
    # rather than rendering the historic frameset / iframe page.
    response = wsgi_app.get("/NO_SITE/check_mk/index.py")
    assert response.status_code == HTTPStatus.FOUND

    test_environ = create_environ("/NO_SITE/", method="GET")
    wsgi_app._add_cookies_to_wsgi(test_environ)  # noqa: SLF001

    # request context with cookie yields a user
    assert session.user.id == with_user[0]

    # request context without this cookie yields nobody
    with application_and_request_context(dict(create_environ())):
        assert isinstance(session.user, LoggedInNobody)
        assert session.user.id != with_user[0]


def _oauth_access_token(username: UserId, *, scope: frozenset[ScopeId] = DEFAULT_SCOPE) -> str:
    with get_client_store() as clients:
        registration = clients.register(["https://client.example/callback"], None)
    assert registration.is_ok()
    with get_token_store() as tokens:
        token = tokens.issue_delegated_token(
            username,
            serial=0,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            resource=None,
            scope=scope,
            client_id=registration.ok.client_id,
        )
    assert token.is_ok()
    return token.ok.access


def test_login_with_oauth_token(with_user: tuple[UserId, str], flask_app: flask.Flask) -> None:
    username, _ = with_user
    access_token = _oauth_access_token(username)
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": f"Bearer {access_token}"}
    ):
        assert type(session.user) is LoggedInUser
        assert session.user.id == username
        # Confirms the request authenticated as *this* token's user, not just "some" user.
        last_login = load_custom_attr(user_id=username, key="last_login", parser=literal_eval)
        assert last_login is not None
        assert last_login["auth_type"] == "oauth"


def test_read_scoped_oauth_token_narrows_what_the_user_may_do(
    with_user: tuple[UserId, str], flask_app: flask.Flask
) -> None:
    """The whole point of the scope: the user's roles are the ceiling, not the floor.

    with_user has the "user" role, which grants general.act -- but the token
    was only granted read, so the intersection denies it.
    """
    username, _ = with_user
    access_token = _oauth_access_token(username)
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": f"Bearer {access_token}"}
    ):
        assert session.user.may("general.use")
        assert not session.user.may("general.act")


def test_write_scoped_oauth_token_leaves_the_users_permissions_alone(
    with_user: tuple[UserId, str], flask_app: flask.Flask
) -> None:
    username, _ = with_user
    access_token = _oauth_access_token(username, scope=frozenset({ScopeId.WRITE}))
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": f"Bearer {access_token}"}
    ):
        assert session.user.may("general.act")


def _legacy_bearer_header(username: UserId, password: str) -> str:
    return f"Bearer {username} {password}"


def _oauth_bearer_header(username: UserId, password: str) -> str:
    return "Bearer " + _oauth_access_token(username)


@pytest.mark.parametrize("make_header", [_legacy_bearer_header, _oauth_bearer_header])
def test_token_auth_is_not_exchangeable_for_a_session_cookie(
    make_header: Callable[[UserId, str], str],
    with_user: tuple[UserId, str],
    flask_app: flask.Flask,
) -> None:
    """A cookie outlives the token and is not restricted by whatever the token was granted."""
    username, password = with_user
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": make_header(username, password)}
    ):
        flask_app.preprocess_request()
        response = flask_app.process_response(http.Response())

    assert not [
        cookie
        for cookie in response.headers.getlist("Set-Cookie")
        if cookie.startswith(auth_cookie_name())
    ]
    assert not load_session_infos(username)


def test_scope_denial_fails_explicitly(
    with_user: tuple[UserId, str], flask_app: flask.Flask
) -> None:
    """Check that permission denial based on the token's scope fails with MKInsufficientScope."""
    username, _ = with_user
    access_token = _oauth_access_token(username)

    with (
        flask_app.test_request_context(
            "/",
            method="GET",
            headers={"Authorization": f"Bearer {access_token}"},
        ),
        pytest.raises(MKInsufficientScope),
    ):
        session.user.need_permission("general.act")


def test_login_with_invalid_oauth_bearer_token(flask_app: flask.Flask) -> None:
    with flask_app.test_request_context(
        "/", method="GET", headers={"Authorization": "Bearer not-a-real-token"}
    ):
        assert isinstance(session.user, LoggedInNobody)


def test_login_with_expired_oauth_bearer_token(
    with_user: tuple[UserId, str], flask_app: flask.Flask
) -> None:
    username, _ = with_user
    access_token = _oauth_access_token(username)
    with (
        time_machine.travel(datetime.now(UTC) + timedelta(minutes=10)),
        flask_app.test_request_context(
            "/", method="GET", headers={"Authorization": f"Bearer {access_token}"}
        ),
    ):
        assert isinstance(session.user, LoggedInNobody)


def test_authenticate_success(flask_app: flask.Flask, user_id: UserId) -> None:
    assert user.id is None

    with flask_app.test_request_context(
        environ_overrides={"REMOTE_USER": user_id},
    ):
        flask_app.preprocess_request()
        with login.authenticate(UserPermissions({}, {}, {}, [])) as authenticated:
            assert authenticated is True
            assert user.id == user_id

    assert user.id is None  # type: ignore[unreachable]


@pytest.mark.usefixtures("with_user")
def test_authenticate_fails(flask_app: flask.Flask) -> None:
    assert user.id is None

    with (
        flask_app.test_request_context(),
        login.authenticate(UserPermissions({}, {}, {}, [])) as authenticated,
    ):
        assert authenticated is False
        assert user.id is None

    assert user.id is None


@pytest.fixture(name="pre_16_cookie")
def fixture_pre_16_cookie() -> Iterator[str]:
    environ = dict(
        create_environ(),
        HTTP_COOKIE="xyz=123; auth_stable=lärs:1534272374.61:1f59cac3fcd5bcc389e4f8397bed315b; abc=123".encode(),
    )

    with application_and_request_context(environ):
        yield "auth_stable"


@pytest.fixture(name="pre_20_cookie")
def fixture_pre_20_cookie() -> Iterator[str]:
    environ = dict(
        create_environ(),
        HTTP_COOKIE="xyz=123; auth_stable=lärs:1534272374.61:1f59cac3fcd5bcc389e4f8397bed315b; abc=123".encode(),
    )

    with application_and_request_context(environ):
        yield "auth_stable"


@pytest.fixture(name="session_id")
def fixture_session_id(flask_app: flask.Flask, with_user: tuple[UserId, str]) -> Generator[str]:
    with flask_app.test_request_context(
        environ_overrides={"REMOTE_USER": with_user[0]},
    ):
        flask_app.preprocess_request()
        assert session.user.id == with_user[0]
        session_id = session.session_info.session_id
        # Finalize the response to allow the session to be persisted and the cookie to be set.
        response = flask_app.process_response(http.Response())

    # Extract the cookie and prepare a request header
    cookie: SimpleCookie = SimpleCookie(response.headers["Set-Cookie"])
    cookie_headers = [cookie.output(header="Cookie").split(" ", 1)]

    with flask_app.test_request_context(headers=cookie_headers):
        flask_app.preprocess_request()
        # We ensure that the cookie has been sent along.
        cookie_name = list(cookie.keys())[0]
        assert request.cookies[cookie_name] == list(cookie.values())[0].value

        yield session_id


@pytest.fixture(name="current_cookie")
def fixture_current_cookie(with_user: tuple[UserId, str], session_id: str) -> Iterator[str]:
    user_id = with_user[0]
    cookie_name = auth_cookie_name()
    cookie_value = auth_cookie_value(user_id, session_id)

    environ = {**create_environ(), "HTTP_COOKIE": f"{cookie_name}={cookie_value}"}

    with application_and_request_context(environ):
        yield cookie_name


def test_parse_auth_cookie_allow_current(
    current_cookie: str, with_user: tuple[UserId, str], session_id: str
) -> None:
    assert (cookie := request.cookies.get(current_cookie, type=str))
    assert auth.parse_and_check_cookie(cookie) == (
        with_user[0],
        session_id,
        generate_auth_hash(with_user[0], session_id),
    )


def test_web_server_auth_session(flask_app: flask.Flask, user_id: UserId) -> None:
    environ = dict(create_environ(), REMOTE_USER=str(user_id))

    with flask_app.app_context():
        with flask_app.request_context(create_environ()):
            flask_app.preprocess_request()
            assert user.id is None

        with flask_app.request_context(environ):
            flask_app.preprocess_request()
            with login.authenticate(UserPermissions({}, {}, {}, [])) as authenticated:
                assert authenticated is True
                assert user.id == user_id
                assert session.user.id == user.id  # type: ignore[unreachable]

        with flask_app.request_context(create_environ()):
            flask_app.preprocess_request()
            assert user.id is None


@pytest.fixture(name="user_login")
def fixture_user_login(
    wsgi_app: WebTestAppForCMK,
    with_user: tuple[UserId, str],
) -> Iterator[WebTestAppForCMK]:
    """Define the operator to be used for validation, based on user's login status."""
    wsgi_app.login(*with_user)
    yield wsgi_app
    session.logout()


def test_auth_session_times(user_login: WebTestAppForCMK, auth_request: http.Request) -> None:
    wsgi_app_ = user_login
    wsgi_app_.get(auth_request)
    assert session.session_info.started_at is not None
    assert session.user.id == auth_request.environ["REMOTE_USER"]
    session_id = session.session_info.session_id
    started_at = session.session_info.started_at
    last_activity = session.session_info.last_activity

    wsgi_app_.get(auth_request)
    assert session.session_info.session_id == session_id
    assert session.session_info.started_at == started_at
    # tried it with time.sleep and ">".
    assert session.session_info.last_activity >= last_activity


def _validate_check_and_process_file_complete(expected_state: str) -> bool:
    return session.check_and_update_session_state() == expected_state


@pytest.mark.parametrize(
    "two_factor_creds, expected_state_two_factor_setting, expected_state",
    [
        pytest.param(
            {
                "webauthn_credentials": {},
                "backup_codes": [],
                "totp_credentials": {
                    "83deaab4-d3cc-4c43-8928-6f3da4c37f17": {
                        "credential_id": "83deaab4-d3cc-4c43-8928-6f3da4c37f17",
                        "secret": b"\xf4x\x13\x1d\x12g\t\xe6R\xa6",
                        "version": 1,
                        "registered_at": int(datetime.now().timestamp()),
                        "alias": "",
                    }
                },
            },
            True,
            "second_factor_auth_needed",
        ),
        pytest.param(
            {
                "webauthn_credentials": {},
                "backup_codes": [],
                "totp_credentials": {},
            },
            False,
            "logged_in",
        ),
    ],
)
@pytest.mark.usefixtures("user_login", "auth_request")
def test_check_and_update_two_factor_auth(
    two_factor_creds: TwoFactorCredentials,
    expected_state_two_factor_setting: bool,
    expected_state: str,
) -> None:
    try:
        session.logout()
        assert session.session_info.session_state == "credentials_needed"

        save_two_factor_credentials(session.user.ident, two_factor_creds)
        assert is_two_factor_login_enabled(session.user.ident) == expected_state_two_factor_setting
        wait_until(
            lambda: _validate_check_and_process_file_complete(expected_state=expected_state),
            timeout=10,
        )
    finally:
        save_two_factor_credentials(
            session.user.ident,
            {
                "webauthn_credentials": {},
                "backup_codes": [],
                "totp_credentials": {},
            },
        )
        session.logout()


def _validate_pw_change_file_saved(expected_password_change_setting: int) -> bool:
    save_custom_attr(session.user.ident, "enforce_pw_change", str(expected_password_change_setting))
    return (
        load_custom_attr(user_id=session.user.ident, key="enforce_pw_change", parser=saveint)
        == expected_password_change_setting
    )


@pytest.mark.parametrize(
    "expected_password_change_setting, expected_state",
    [
        pytest.param(
            1,
            "password_change_needed",
        ),
        pytest.param(
            0,
            "logged_in",
        ),
    ],
)
@pytest.mark.usefixtures("user_login", "auth_request")
def test_check_and_update_password_change(
    expected_password_change_setting: int, expected_state: str
) -> None:
    try:
        session.logout()
        assert session.session_info.session_state == "credentials_needed"

        wait_until(
            lambda: _validate_pw_change_file_saved(expected_password_change_setting), timeout=10
        )
        wait_until(
            lambda: _validate_check_and_process_file_complete(expected_state=expected_state),
            timeout=10,
        )
    finally:
        wait_until(lambda: _validate_pw_change_file_saved(0), timeout=10)
        session.logout()


def simplified_auth_check_true() -> bool:
    return True


def simplified_auth_check_false() -> bool:
    return False


@pytest.mark.parametrize(
    "two_fa_auth_needed, two_fa_setup_needed, pw_changed_needed, starting_state, expected_state",
    [
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "credentials_needed",
            "second_factor_auth_needed",
            id="cn_to_sfan_auth_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_false,
            "credentials_needed",
            "second_factor_auth_needed",
            id="cn_to_sfan_auth_setup_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "credentials_needed",
            "second_factor_auth_needed",
            id="cn_to_sfan_auth_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_true,
            simplified_auth_check_false,
            "credentials_needed",
            "second_factor_setup_needed",
            id="cn_to_sfsn_setup_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "credentials_needed",
            "second_factor_setup_needed",
            id="cn_to_sfsn_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_true,
            "credentials_needed",
            "password_change_needed",
            id="cn_to_pcn_password_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "second_factor_auth_needed",
            "logged_in",
            id="sfan_to_li_auth_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_false,
            "second_factor_auth_needed",
            "logged_in",
            id="sfan_to_li_auth_setup_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "second_factor_auth_needed",
            "password_change_needed",
            id="sfan_to_pcn_auth_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "second_factor_auth_needed",
            "password_change_needed",
            id="sfan_to_pcn_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_true,
            "second_factor_auth_needed",
            "password_change_needed",
            id="sfan_to_pcn_password_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "second_factor_setup_needed",
            "logged_in",
            id="sfsn_to_li_auth_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_false,
            "second_factor_setup_needed",
            "logged_in",
            id="sfsn_to_li_auth_setup_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "second_factor_setup_needed",
            "password_change_needed",
            id="sfsn_to_pcn_auth_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "second_factor_setup_needed",
            "password_change_needed",
            id="sfsn_to_pcn_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_true,
            "second_factor_setup_needed",
            "password_change_needed",
            id="sfsn_to_pcn_password_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_auth_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_false,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_auth_setup_set",
        ),
        pytest.param(
            simplified_auth_check_true,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_auth_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_true,
            simplified_auth_check_true,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_setup_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_true,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_password_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "credentials_needed",
            "logged_in",
            id="cn_to_li_none_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "second_factor_auth_needed",
            "logged_in",
            id="sfan_to_li_none_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "second_factor_setup_needed",
            "logged_in",
            id="sfsn_to_li_none_set",
        ),
        pytest.param(
            simplified_auth_check_false,
            simplified_auth_check_false,
            simplified_auth_check_false,
            "password_change_needed",
            "logged_in",
            id="pcn_to_li_none_set",
        ),
    ],
)
@pytest.mark.usefixtures("user_login", "auth_request")
def test_state_transition_flow_logic(
    two_fa_auth_needed: Callable[[], bool],
    two_fa_setup_needed: Callable[[], bool],
    pw_changed_needed: Callable[[], bool],
    starting_state: Literal[
        "credentials_needed",
        "password_change_needed",
        "logged_in",
        "second_factor_setup_needed",
        "second_factor_auth_needed",
    ],
    expected_state: Literal[
        "credentials_needed",
        "password_change_needed",
        "logged_in",
        "second_factor_setup_needed",
        "second_factor_auth_needed",
    ],
) -> None:
    try:
        session.logout()
        assert session.session_info.session_state == "credentials_needed"

        state = session.session_info.session_state = starting_state
        ssm = SessionStateMachine(state)
        assert (
            ssm.transition(
                check_if_2fa_auth_is_needed=two_fa_auth_needed,
                check_if_2fa_setup_is_needed=two_fa_setup_needed,
                check_if_pw_change_is_needed=pw_changed_needed,
            )
            == expected_state
        )
    finally:
        session.logout()


@pytest.mark.usefixtures("user_login", "auth_request")
def test_state_transition_invalid_state() -> None:
    try:
        session.logout()
        assert session.session_info.session_state == "credentials_needed"

        state = session.session_info.session_state = "no_a_real_state"  # type: ignore[assignment] # As we are forcing a value not in the Literal

        with pytest.raises(ValueError):
            ssm = SessionStateMachine(state)  # type: ignore[arg-type]  # As we are forcing a value not in the Literal
            ssm.transition(
                check_if_2fa_auth_is_needed=simplified_auth_check_true,
                check_if_2fa_setup_is_needed=simplified_auth_check_true,
                check_if_pw_change_is_needed=simplified_auth_check_true,
            )
    finally:
        session.logout()


def _submit_login_form(wsgi_app: WebTestAppForCMK, username: UserId, password: str) -> str:
    return wsgi_app.post(
        "/NO_SITE/check_mk/login.py",
        params={"_login": 1, "_username": username, "_password": password},
        status=HTTPStatus.OK,
    ).text


@pytest.mark.parametrize(
    "entered_password",
    [
        pytest.param(lambda password: password, id="correct password"),
        pytest.param(lambda _password: "wrong-password", id="wrong password"),
    ],
)
@pytest.mark.usefixtures("request_context", "patch_theme")
def test_login_does_not_reveal_that_an_account_is_locked(
    wsgi_app: WebTestAppForCMK, entered_password: Callable[[str], str]
) -> None:
    with create_and_destroy_user(custom_attrs={"locked": True}, config=active_config) as (
        user_id,
        password,
    ):
        page = _submit_login_form(wsgi_app, user_id, entered_password(password))

    assert "Incorrect username or password" in page
    assert "User is locked" not in page


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_failed_logins_of_locked_accounts_count_towards_the_login_timeout(
    wsgi_app: WebTestAppForCMK,
) -> None:
    with create_and_destroy_user(custom_attrs={"locked": True}, config=active_config) as (
        user_id,
        password,
    ):
        for _ in range(USER_ATTEMPT_LIMIT - 1):
            _submit_login_form(wsgi_app, user_id, password)

        page = _submit_login_form(wsgi_app, user_id, password)

    assert "User is timed out" in page


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_refused_login_records_the_reason_in_the_security_log(
    wsgi_app: WebTestAppForCMK, security_events: list[LoggedSecurityEvent]
) -> None:
    with create_and_destroy_user(custom_attrs={"locked": True}, config=active_config) as (
        user_id,
        password,
    ):
        _submit_login_form(wsgi_app, user_id, password)

    assert any(
        event.summary == "authentication failed"
        and event.details["user"] == user_id
        and event.details.get("reason") == "user_locked"
        for event in security_events
    )
