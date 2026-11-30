#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
import hashlib
import urllib.parse
from collections.abc import Iterator
from datetime import datetime, timedelta, UTC
from http import HTTPStatus

import pytest
import time_machine
from flask import Flask
from pytest_mock import MockerFixture

from cmk.ccc.exceptions import MKTimeout
from cmk.ccc.user import UserId
from cmk.gui import hooks
from cmk.gui.config import Config
from cmk.gui.http import request, response
from cmk.gui.oauth.pages._token import OAuthTokenPage
from cmk.gui.oauth.store._auth_code_store import AuthCodeRecord, AuthCodeStore
from cmk.gui.oauth.store.client_store import get_client_store
from cmk.gui.oauth.token.token_store import get_token_store, IssuedTokens, RefreshTokenRecord
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.scopes import format_scopes, ScopeId
from cmk.gui.userdb import get_user_attributes
from cmk.gui.userdb.store import load_users, save_users
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.utils.redis import disable_redis
from tests.testlib.unit.fake_site import LoggedSecurityEvent
from tests.testlib.unit.gui.users import create_and_destroy_user

_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
# code_verifier is the RFC 7636 appendix B example value (43 characters);
# _stored_record() carries the matching S256 code_challenge.
_NOW = datetime(2030, 1, 1, tzinfo=UTC)
_VALID_FORM = {
    "grant_type": "authorization_code",
    "code": "SplxlOBeZQQYbYS6WxSbIA",
    "client_id": "test-client",
    "code_verifier": "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
}


def _s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _stored_record(
    # The RFC 7636 appendix B challenge, matching _VALID_FORM's code_verifier.
    code_challenge: str = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
    resource: str | None = "https://host/mysite/check_mk/mcp",
    client_id: str = "test-client",
    user_id: str = "alice",
    serial: int = 0,
) -> AuthCodeRecord:
    return AuthCodeRecord(
        user_id=user_id,
        client_id=client_id,
        redirect_uri="https://client.example/callback",
        scope="read",
        resource=resource,
        code_challenge=code_challenge,
        serial=serial,
    )


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def seeded_test_client(flask_app: Flask) -> None:  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    # Issued tokens reference their client (tokens.client_id), so _VALID_FORM's
    # client has to exist in the registry for redemption to succeed. Raw SQL
    # because register() mints its own client_id.
    with get_client_store() as store:
        store._connection.execute(  # noqa: SLF001
            """
            INSERT OR IGNORE INTO clients (client_id, redirect_uris, client_name, registered_at)
            VALUES ('test-client', '["https://client.example/callback"]', NULL, 0)
            """
        )


@pytest.mark.usefixtures("request_context", "alice")
class TestOAuthTokenPage:
    @pytest.mark.usefixtures("clean_redis")
    def test_redeems_a_stored_code_for_an_access_token(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK
            assert isinstance(response.json, dict)
            assert response.json["token_type"] == "Bearer"
            access_token = response.json["access_token"]
            assert isinstance(access_token, str)
            assert access_token
            with get_token_store() as store:
                assert store.get_refresh_token(response.json["refresh_token"]) is not None

    @pytest.mark.usefixtures("clean_redis")
    def test_the_minted_token_carries_the_scope_the_code_was_bound_to(
        self, flask_app: Flask
    ) -> None:
        record = _stored_record()
        AuthCodeStore().store(
            _VALID_FORM["code"], record.model_copy(update={"scope": "read write"})
        )
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert isinstance(response.json, dict)
            assert response.json["scope"] == "read write"
            # The response is not just a claim: it is what the token really
            # grants, as stored alongside the token itself.
            with get_token_store() as store:
                stored = store.get_by_token(response.json["access_token"])
            assert stored is not None
            assert format_scopes(stored.scope) == "read write"

    @pytest.mark.usefixtures("clean_redis")
    def test_ignores_a_scope_sent_with_the_token_request(self, flask_app: Flask) -> None:
        # The user approved read at the authorize endpoint; the client must not
        # be able to talk itself into more at redemption time.
        AuthCodeStore().store(
            _VALID_FORM["code"], _stored_record().model_copy(update={"scope": "read"})
        )
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "scope": "read write"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert isinstance(response.json, dict)
            assert response.json["scope"] == "read"

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_redemption_when_the_client_was_deleted(self, flask_app: Flask) -> None:
        # The client can be deleted (Setup > Registered OAuth clients) between
        # receiving the code and redeeming it; a code issued to a client that
        # no longer exists must not become a token.
        with get_client_store() as store:
            registered = store.register(["https://client.example/callback"], None)
        assert registered.is_ok()
        AuthCodeStore().store(
            _VALID_FORM["code"], _stored_record(client_id=registered.ok.client_id)
        )
        with get_client_store() as store:
            store.delete([registered.ok.client_id])
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "client_id": registered.ok.client_id}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_code_of_a_user_deleted_since_it_was_issued(
        self, flask_app: Flask, load_config: Config
    ) -> None:
        with create_and_destroy_user(username="bob", config=load_config) as (bob, _password):
            AuthCodeStore().store(_VALID_FORM["code"], _stored_record(user_id=bob))

        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_code_of_a_locked_user(self, flask_app: Flask, load_config: Config) -> None:
        with create_and_destroy_user(
            username="bob", custom_attrs={"locked": True}, config=load_config
        ) as (bob, _password):
            AuthCodeStore().store(_VALID_FORM["code"], _stored_record(user_id=bob))

            with flask_app.test_request_context(method="POST", data=_VALID_FORM):
                flask_app.preprocess_request()
                OAuthTokenPage().handle_page(
                    PageContext(
                        config=Config(),
                        request=request,
                        transactions=transactions,
                        session=session,
                        user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                    )
                )

                assert response.status_code == HTTPStatus.BAD_REQUEST
                assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_returns_a_different_access_token_for_each_code(self, flask_app: Flask) -> None:
        AuthCodeStore().store("first-code", _stored_record())
        AuthCodeStore().store("second-code", _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code": "first-code"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )
            assert isinstance(response.json, dict)
            first_access_token = response.json["access_token"]

        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code": "second-code"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )
            assert isinstance(response.json, dict)
            second_access_token = response.json["access_token"]

        assert first_access_token != second_access_token

    def test_returns_405_when_method_is_not_post(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="GET"):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.METHOD_NOT_ALLOWED

    def test_rejects_a_non_form_content_type(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(
            method="POST",
            data='{"grant_type": "authorization_code"}',
            content_type="application/json",
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.usefixtures("clean_redis")
    def test_accepts_a_form_content_type_with_charset_parameter(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST",
            data=urllib.parse.urlencode(_VALID_FORM),
            content_type="application/x-www-form-urlencoded; charset=UTF-8",
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    def test_ignores_a_grant_type_in_the_query_string(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(
            "/oauth_token.py?grant_type=authorization_code",
            method="POST",
            content_type=_FORM_CONTENT_TYPE,
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    def test_rejects_a_missing_grant_type(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="POST", content_type=_FORM_CONTENT_TYPE):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    def test_treats_an_empty_grant_type_as_missing(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="POST", data={"grant_type": ""}):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.parametrize("grant_type", ["client_credentials", "no-such-grant"])
    def test_rejects_unsupported_grant_types(self, flask_app: Flask, grant_type: str) -> None:
        with flask_app.test_request_context(method="POST", data={"grant_type": grant_type}):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "unsupported_grant_type"}

    @pytest.mark.parametrize("param", ["code", "client_id", "code_verifier"])
    def test_rejects_a_missing_required_parameter(self, flask_app: Flask, param: str) -> None:
        form = {name: value for name, value in _VALID_FORM.items() if name != param}
        with flask_app.test_request_context(method="POST", data=form):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.parametrize("param", ["code", "client_id", "code_verifier"])
    def test_treats_an_empty_required_parameter_as_missing(
        self, flask_app: Flask, param: str
    ) -> None:
        with flask_app.test_request_context(method="POST", data={**_VALID_FORM, param: ""}):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.parametrize(
        "param",
        [
            "grant_type",
            "code",
            "client_id",
            "code_verifier",
            "redirect_uri",
            "resource",
            "refresh_token",
        ],
    )
    def test_rejects_a_duplicated_parameter(self, flask_app: Flask, param: str) -> None:
        # Appended twice: redirect_uri/resource are not in _VALID_FORM, so
        # one extra occurrence alone would not make them duplicates.
        duplicate = urllib.parse.urlencode({param: _VALID_FORM.get(param, "anything")})
        body = "&".join((urllib.parse.urlencode(_VALID_FORM), duplicate, duplicate))
        with flask_app.test_request_context(
            method="POST", data=body, content_type=_FORM_CONTENT_TYPE
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.parametrize(
        "code_verifier",
        [
            "a" * 42,  # below the 43-character minimum
            "a" * 129,  # above the 128-character maximum
            "a" * 42 + "!",  # character outside the unreserved set
            "a" * 42 + "+",
        ],
    )
    def test_rejects_a_malformed_code_verifier(self, flask_app: Flask, code_verifier: str) -> None:
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code_verifier": code_verifier}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    @pytest.mark.usefixtures("clean_redis")
    @pytest.mark.parametrize("code_verifier", ["a" * 43, "a" * 128])
    def test_accepts_code_verifier_length_boundaries(
        self, flask_app: Flask, code_verifier: str
    ) -> None:
        AuthCodeStore().store(
            _VALID_FORM["code"], _stored_record(code_challenge=_s256_challenge(code_verifier))
        )
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code_verifier": code_verifier}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_wrong_code_verifier(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code_verifier": "b" * 43}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_non_ascii_stored_challenge(self, flask_app: Flask) -> None:
        # The challenge is stored as the client sent it; comparing it must
        # yield invalid_grant, not blow up on the encoding.
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record(code_challenge="ü" * 43))
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_a_failed_verifier_check_burns_the_code(self, flask_app: Flask) -> None:
        # The code is consumed before verification, so after one wrong
        # attempt even the correct verifier cannot redeem it anymore.
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "code_verifier": "b" * 43}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )
            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_client_id_the_code_was_not_issued_to(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "client_id": "other-client"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_redirect_uri_that_does_not_match_the_stored_one(
        self, flask_app: Flask
    ) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "redirect_uri": "https://evil.example/callback"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_accepts_a_redirect_uri_matching_the_stored_one(self, flask_app: Flask) -> None:
        # OAuth 2.0 clients still send redirect_uri (OAuth 2.1 removed it);
        # a matching value must keep working.
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST",
            data={**_VALID_FORM, "redirect_uri": "https://client.example/callback"},
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_resource_that_does_not_match_the_stored_one(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST",
            data={**_VALID_FORM, "resource": "https://host/othersite/check_mk/mcp"},
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_accepts_a_resource_matching_the_stored_one(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST",
            data={**_VALID_FORM, "resource": "https://host/mysite/check_mk/mcp"},
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_a_resource_when_none_was_bound(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record(resource=None))
        with flask_app.test_request_context(
            method="POST",
            data={**_VALID_FORM, "resource": "https://host/mysite/check_mk/mcp"},
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    @pytest.mark.parametrize("param", ["redirect_uri", "resource"])
    def test_treats_an_empty_optional_binding_parameter_as_omitted(
        self, flask_app: Flask, param: str
    ) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(method="POST", data={**_VALID_FORM, param: ""}):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    @pytest.mark.usefixtures("clean_redis")
    def test_ignores_a_scope_parameter(self, flask_app: Flask) -> None:
        # RFC 6749 section 3.2: unrecognized parameters are ignored; scope
        # for the eventual token comes only from the stored record.
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(
            method="POST", data={**_VALID_FORM, "scope": "admin everything"}
        ):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.OK

    @pytest.mark.usefixtures("clean_redis")
    def test_rejects_an_unknown_code(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_a_code_can_be_redeemed_only_once(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )
            assert response.status_code == HTTPStatus.OK

        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_grant"}

    @pytest.mark.usefixtures("clean_redis")
    def test_no_token_is_issued_when_the_store_is_unavailable(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            with disable_redis():
                OAuthTokenPage().handle_page(
                    PageContext(
                        config=Config(),
                        request=request,
                        transactions=transactions,
                        session=session,
                        user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                    )
                )

            assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
            assert b"access_token" not in response.get_data()

    @pytest.mark.usefixtures("clean_redis")
    def test_logs_security_event_when_the_store_is_unavailable(
        self, flask_app: Flask, mocker: MockerFixture
    ) -> None:
        mock_log = mocker.patch("cmk.gui.oauth.pages._token.log_security_event")
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            with disable_redis():
                OAuthTokenPage().handle_page(
                    PageContext(
                        config=Config(),
                        request=request,
                        transactions=transactions,
                        session=session,
                        user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                    )
                )

        mock_log.assert_called_once()
        assert mock_log.call_args.args[0].details["reason"] == "failed to redeem authorization code"

    @pytest.mark.usefixtures("clean_redis")
    def test_treats_a_request_timeout_as_a_store_failure(
        self, flask_app: Flask, mocker: MockerFixture
    ) -> None:
        # A timeout inside consume() takes the store-outage path, not the framework's handling.
        mocker.patch.object(AuthCodeStore, "consume", side_effect=MKTimeout)
        mock_log = mocker.patch("cmk.gui.oauth.pages._token.log_security_event")
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR

        mock_log.assert_called_once()

    @pytest.mark.usefixtures("clean_redis")
    def test_logs_the_exception_when_the_store_is_unavailable(
        self, flask_app: Flask, mocker: MockerFixture
    ) -> None:
        # The security event carries only a static reason; the log entry with
        # the traceback is the only place the actual cause ends up.
        mock_logger = mocker.patch("cmk.gui.oauth.pages._token.logger")
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            with disable_redis():
                OAuthTokenPage().handle_page(
                    PageContext(
                        config=Config(),
                        request=request,
                        transactions=transactions,
                        session=session,
                        user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                    )
                )

        mock_logger.exception.assert_called_once()

    @pytest.mark.usefixtures("clean_redis")
    def test_token_response_is_not_cacheable(self, flask_app: Flask) -> None:
        AuthCodeStore().store(_VALID_FORM["code"], _stored_record())
        with flask_app.test_request_context(method="POST", data=_VALID_FORM):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.headers.get("Cache-Control") == "no-store"

    def test_error_response_is_not_cacheable(self, flask_app: Flask) -> None:
        with flask_app.test_request_context(method="POST", data={"grant_type": "refresh_token"}):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.headers.get("Cache-Control") == "no-store"


_GRANT_LIFETIME = timedelta(days=365)


@pytest.fixture(name="alice")
def fixture_alice(load_config: Config) -> Iterator[UserId]:
    # Redeeming a code and refreshing re-check the user, so it has to exist for real.
    with create_and_destroy_user(username="alice", config=load_config) as (user_id, _password):
        yield user_id


def _start_grant(client_id: str = "test-client", user_id: UserId = UserId("alice")) -> IssuedTokens:
    now = datetime.now(UTC)
    with get_token_store() as store:
        started = store.start_grant(
            user_id,
            serial=0,
            resource="https://host/mysite/check_mk/mcp",
            scope=frozenset({ScopeId.READ, ScopeId.WRITE}),
            client_id=client_id,
            expires_at=now + _GRANT_LIFETIME,
            refresh_token_expires_at=now + timedelta(days=30),
            access_token_expires_at=now + timedelta(hours=48),
        )
    assert started.is_ok()
    return started.ok


def _refresh(
    flask_app: Flask,
    refresh_token: str,
    client_id: str = "test-client",
    config: Config | None = None,
) -> tuple[int, object]:
    config = config or Config()
    with flask_app.test_request_context(
        method="POST",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        },
    ):
        flask_app.preprocess_request()
        OAuthTokenPage().handle_page(
            PageContext(
                config=config,
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(config, all_permissions()),
            )
        )
        return response.status_code, response.json


def _refreshed_tokens(flask_app: Flask, refresh_token: str) -> tuple[str, str]:
    status, body = _refresh(flask_app, refresh_token)
    assert status == HTTPStatus.OK
    assert isinstance(body, dict)
    return body["access_token"], body["refresh_token"]


@pytest.mark.usefixtures("request_context", "alice")
class TestRefreshTokenGrant:
    def test_a_refresh_yields_an_access_token_of_the_original_authorization(
        self, flask_app: Flask
    ) -> None:
        refresh_token = _start_grant().refresh

        status, body = _refresh(flask_app, refresh_token)

        assert status == HTTPStatus.OK
        assert isinstance(body, dict)
        assert body["token_type"] == "Bearer"
        assert body["scope"] == "read write"
        with get_token_store() as store:
            stored = store.get_by_token(body["access_token"])
        assert stored is not None
        assert stored.is_valid()
        assert (stored.user_id, stored.client_id, stored.scope, stored.resource) == (
            "alice",
            "test-client",
            frozenset({ScopeId.READ, ScopeId.WRITE}),
            "https://host/mysite/check_mk/mcp",
        )

    @pytest.mark.parametrize("param", ["refresh_token", "client_id"])
    def test_rejects_a_missing_required_parameter(self, flask_app: Flask, param: str) -> None:
        form = {
            "grant_type": "refresh_token",
            "refresh_token": _start_grant().refresh,
            "client_id": "test-client",
        }
        del form[param]
        with flask_app.test_request_context(method="POST", data=form):
            flask_app.preprocess_request()
            OAuthTokenPage().handle_page(
                PageContext(
                    config=Config(),
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(Config(), all_permissions()),
                )
            )

            assert response.status_code == HTTPStatus.BAD_REQUEST
            assert response.json == {"error": "invalid_request"}

    def test_a_refresh_token_presented_by_another_client_is_rejected_and_stays_usable(
        self, flask_app: Flask
    ) -> None:
        refresh_token = _start_grant().refresh

        assert _refresh(flask_app, refresh_token, client_id="other-client") == (
            HTTPStatus.BAD_REQUEST,
            {"error": "invalid_grant"},
        )
        status, _body = _refresh(flask_app, refresh_token)

        assert status == HTTPStatus.OK

    def test_rejects_an_unknown_refresh_token(self, flask_app: Flask) -> None:
        assert _refresh(flask_app, "cmkr1.never-issued") == (
            HTTPStatus.BAD_REQUEST,
            {"error": "invalid_grant"},
        )

    def test_rejects_a_refresh_token_past_its_lifetime(self, flask_app: Flask) -> None:
        refresh_token = _start_grant().refresh

        with time_machine.travel(datetime.now(UTC) + timedelta(days=31)):
            assert _refresh(flask_app, refresh_token) == (
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_grant"},
            )

    def test_rejects_a_refresh_token_of_a_deleted_user(
        self, flask_app: Flask, load_config: Config
    ) -> None:
        with create_and_destroy_user(username="bob", config=load_config) as (bob, _password):
            refresh_token = _start_grant(user_id=bob).refresh

        assert _refresh(flask_app, refresh_token) == (
            HTTPStatus.BAD_REQUEST,
            {"error": "invalid_grant"},
        )
        with create_and_destroy_user(username="bob", config=load_config):
            assert _refresh(flask_app, refresh_token)[0] == HTTPStatus.BAD_REQUEST

    def test_rejects_a_refresh_token_of_a_locked_user(
        self, flask_app: Flask, load_config: Config
    ) -> None:
        with create_and_destroy_user(
            username="bob", custom_attrs={"locked": True}, config=load_config
        ) as (bob, _password):
            refresh_token = _start_grant(user_id=bob).refresh

            assert _refresh(flask_app, refresh_token) == (
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_grant"},
            )
        with create_and_destroy_user(username="bob", config=load_config):
            assert _refresh(flask_app, refresh_token)[0] == HTTPStatus.BAD_REQUEST

    def test_replaying_a_used_refresh_token_ends_the_whole_grant(self, flask_app: Flask) -> None:
        refresh_token = _start_grant().refresh
        access_token, successor = _refreshed_tokens(flask_app, refresh_token)

        assert _refresh(flask_app, refresh_token) == (
            HTTPStatus.BAD_REQUEST,
            {"error": "invalid_grant"},
        )

        assert _refresh(flask_app, successor) == (
            HTTPStatus.BAD_REQUEST,
            {"error": "invalid_grant"},
        )
        with get_token_store() as store:
            assert store.get_by_token(access_token) is None

    def test_replaying_a_used_refresh_token_is_logged_as_a_security_event(
        self, flask_app: Flask, security_events: list[LoggedSecurityEvent]
    ) -> None:
        refresh_token = _start_grant().refresh
        _refreshed_tokens(flask_app, refresh_token)

        _refresh(flask_app, refresh_token)

        assert [
            (e.summary, e.details["user"], e.details["client_id"], e.details["remote_ip"])
            for e in security_events
        ] == [("oauth refresh token reused, grant revoked", "alice", "test-client", None)]


def _sessions(
    *,
    grant_lifetime: timedelta = timedelta(days=365),
    refresh_token_lifetime: timedelta = timedelta(days=30),
    access_token_lifetime: timedelta = timedelta(hours=48),
) -> Config:
    return Config(
        oauth_sessions={
            "grant_lifetime": int(grant_lifetime.total_seconds()),
            "refresh_token_lifetime": int(refresh_token_lifetime.total_seconds()),
            "access_token_lifetime": int(access_token_lifetime.total_seconds()),
        }
    )


def _redeem(flask_app: Flask, config: Config, serial: int = 0) -> dict[str, object]:
    AuthCodeStore().store(_VALID_FORM["code"], _stored_record(serial=serial))
    with flask_app.test_request_context(method="POST", data=_VALID_FORM):
        flask_app.preprocess_request()
        OAuthTokenPage().handle_page(
            PageContext(
                config=config,
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(config, all_permissions()),
            )
        )
        assert response.status_code == HTTPStatus.OK
        assert isinstance(response.json, dict)
        return response.json


def _stored_refresh_token(body: dict[str, object]) -> RefreshTokenRecord:
    refresh_token = body["refresh_token"]
    assert isinstance(refresh_token, str)
    with get_token_store() as store:
        record = store.get_refresh_token(refresh_token)
    assert record is not None
    return record


@pytest.mark.usefixtures("request_context", "clean_redis", "alice")
class TestOAuthSessionSettings:
    def test_an_unconfigured_site_uses_the_default_lifetimes(self, flask_app: Flask) -> None:
        with time_machine.travel(_NOW, tick=False):
            body = _redeem(flask_app, Config())

            stored = _stored_refresh_token(body)
        assert body["expires_in"] == 48 * 3600
        assert stored.expires_at == _NOW + timedelta(days=30)
        assert stored.grant.expires_at == _NOW + timedelta(days=365)

    def test_configured_lifetimes_apply_to_a_redeemed_grant(self, flask_app: Flask) -> None:
        config = _sessions(
            grant_lifetime=timedelta(days=7),
            refresh_token_lifetime=timedelta(days=2),
            access_token_lifetime=timedelta(hours=2),
        )

        with time_machine.travel(_NOW, tick=False):
            body = _redeem(flask_app, config)

            stored = _stored_refresh_token(body)
        assert stored.grant.expires_at == _NOW + timedelta(days=7)
        assert stored.expires_at == _NOW + timedelta(days=2)
        assert body["expires_in"] == 2 * 3600

    def test_configured_lifetimes_apply_to_a_refresh(self, flask_app: Flask) -> None:
        config = _sessions(
            refresh_token_lifetime=timedelta(days=2), access_token_lifetime=timedelta(hours=2)
        )

        with time_machine.travel(_NOW, tick=False):
            status, body = _refresh(flask_app, _start_grant().refresh, config=config)

            assert status == HTTPStatus.OK
            assert isinstance(body, dict)
            stored = _stored_refresh_token(body)
        assert stored.expires_at == _NOW + timedelta(days=2)
        assert body["expires_in"] == 2 * 3600


def _change_serial(user_id: UserId, serial: int) -> None:
    """Set the user's serial as a password change does, without the OAuth cleanup."""
    users = load_users(lock=True)
    users[user_id]["serial"] = serial
    save_users(
        users,
        get_user_attributes([]),
        [],
        now=datetime.now(),
        pprint_value=False,
        call_users_saved_hook=False,
    )


@pytest.mark.usefixtures("request_context", "clean_redis", "alice")
def test_a_grant_approved_after_a_password_change_survives_later_user_saves(
    flask_app: Flask,
) -> None:
    _change_serial(UserId("alice"), 2)
    body = _redeem(flask_app, Config(), serial=2)

    hooks.call("users-saved", load_users())

    with get_token_store() as store:
        assert store.get_refresh_token(str(body["refresh_token"])) is not None


@pytest.mark.usefixtures("request_context", "clean_redis", "alice")
def test_rejects_a_code_approved_before_a_password_change(flask_app: Flask) -> None:
    AuthCodeStore().store(_VALID_FORM["code"], _stored_record(serial=0))
    _change_serial(UserId("alice"), 1)

    with flask_app.test_request_context(method="POST", data=_VALID_FORM):
        flask_app.preprocess_request()
        OAuthTokenPage().handle_page(
            PageContext(
                config=Config(),
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(Config(), all_permissions()),
            )
        )

        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.json == {"error": "invalid_grant"}
