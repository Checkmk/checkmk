#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"

import importlib.machinery
import importlib.util
import os.path
import types
from http import HTTPStatus
from typing import override

import flask
import pytest
from flask import request
from werkzeug.test import create_environ

from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from cmk.gui.pages import Page, page_registry, PageContext, PageEndpoint
from tests.testlib.unit.gui.web_test_app import CmkTestResponse, WebTestAppForCMK


def search_up(search_path: str, start_path: str) -> str:
    current_path = start_path

    while True:
        full_path = os.path.join(current_path, search_path)
        if os.path.exists(full_path):
            return os.path.abspath(full_path)

        new_path = os.path.dirname(current_path)

        if new_path == current_path:
            raise ValueError(f"Path {search_path!r} not found starting from {start_path!r}")

        current_path = new_path


@pytest.mark.usefixtures("request_context")
def test_wsgi_app() -> None:
    app_file = search_up(
        "packages/cmk-wsgi/cmk/gui/wsgi/applications/index.wsgi", os.path.dirname(__file__)
    )
    imported = _import_file(app_file)
    wsgi_app = imported.Application
    env = create_environ()

    def start_response(
        status: str, response_headers: list[tuple[str, str]], exc_info: object | None = None
    ) -> None:
        pass

    assert wsgi_app.wsgi.config_loader.mode == "default"
    wsgi_app(env, start_response)
    assert wsgi_app.wsgi.config_loader.mode == "imported"


def _import_file(file_name: str) -> types.ModuleType:
    loader = importlib.machinery.SourceFileLoader("index", file_name)
    # Not spec_from_file_location(loader=...): typeshed types it as LoaderProtocol, which still
    # requires load_module(), gone from the loaders since Python 3.15.
    imported = importlib.util.module_from_spec(
        importlib.machinery.ModuleSpec("index", loader, origin=file_name)
    )
    loader.exec_module(imported)
    return imported


def test_request_url(flask_app: flask.Flask) -> None:
    url = "/NO_SITE/check_mk/api/1.0/objects/activation_run/123/actions/wait-for-completion/invoke"
    with flask_app.test_request_context(
        environ_overrides={
            "apache.version": "foo",
            "PATH_INFO": url,
            "SCRIPT_NAME": url,
        },
    ):
        flask_app.preprocess_request()
        assert request.url == f"http://localhost{url}"


def test_webserver_auth(wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]) -> None:
    username, _ = with_user
    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.UNAUTHORIZED,
    )

    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.UNAUTHORIZED,
        extra_environ={"REMOTE_USER": "unknown_random_dude"},
    )

    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.OK,
        extra_environ={"REMOTE_USER": str(username)},
    )

    wsgi_app.set_authorization(("Basic", ("unknown_random_dude", "foobazbar")))
    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.UNAUTHORIZED,
        extra_environ={"REMOTE_USER": str(username)},
    )


@pytest.mark.usefixtures("patch_theme")
def test_normal_auth(base: str, wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]) -> None:
    username, password = with_user
    wsgi_app.get(
        f"{base}/version", headers={"Accept": "application/json"}, status=HTTPStatus.UNAUTHORIZED
    )

    # Add a failing Basic Auth to check if the other types will succeed.
    wsgi_app.set_authorization(("Basic", ("foobazbar", "foobazbar")))

    resp: CmkTestResponse = wsgi_app.login(username, password)

    assert "Invalid credentials." not in resp.text

    wsgi_app.set_authorization(None)
    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.OK,
    )


def test_openapi_version(
    wsgi_app: WebTestAppForCMK, with_automation_user: tuple[UserId, str]
) -> None:
    username, secret = with_automation_user
    wsgi_app.set_authorization(("Bearer", username + " " + secret))
    resp = wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        status=HTTPStatus.OK,
    )
    assert resp.json["site"] == omd_site()


# Apache resolves (encoded) dot segments before the request reaches the application, so
# PATH_INFO is already the normalized path. Only REQUEST_URI shows what the client sent.
# environ_overrides, unlike extra_environ, wins over the REQUEST_URI the test client sets.
@pytest.mark.parametrize(
    "raw_path",
    [
        "/NO_SITE/check_mk/api/1.0/foo/../version",
        "/NO_SITE/check_mk/api/1.0/foo/%2e%2e/version",
        "/NO_SITE/check_mk/api/1.0/foo/%2E%2E/version",
        "/NO_SITE/check_mk/api/1.0/./version",
        "/NO_SITE/check_mk/api/1.0/%2e/version",
    ],
)
def test_openapi_rejects_dot_segments(
    wsgi_app: WebTestAppForCMK, with_automation_user: tuple[UserId, str], raw_path: str
) -> None:
    username, secret = with_automation_user
    wsgi_app.set_authorization(("Bearer", username + " " + secret))
    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        environ_overrides={"REQUEST_URI": raw_path},
        status=HTTPStatus.BAD_REQUEST,
    )


def test_openapi_allows_dots_in_query_string(
    wsgi_app: WebTestAppForCMK, with_automation_user: tuple[UserId, str]
) -> None:
    username, secret = with_automation_user
    wsgi_app.set_authorization(("Bearer", username + " " + secret))
    wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version",
        headers={"Accept": "application/json"},
        environ_overrides={"REQUEST_URI": "/NO_SITE/check_mk/api/1.0/version?q=../.."},
        status=HTTPStatus.OK,
    )


def test_openapi_app_exception(
    wsgi_app: WebTestAppForCMK, with_automation_user: tuple[UserId, str]
) -> None:
    username, secret = with_automation_user
    wsgi_app.set_authorization(("Bearer", username + " " + secret))
    resp = wsgi_app.get(
        "/NO_SITE/check_mk/api/1.0/version?fail=1",
        headers={"Accept": "application/json"},
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    resp.assert_rest_api_crash()
    assert "detail" in resp.json
    assert "title" in resp.json
    assert "crash_report_url" in resp.json["ext"]["details"]
    assert "check_mk" in resp.json["ext"]["details"]["crash_report_url"]["href"]
    assert "id" in resp.json["ext"]


def test_cmk_automation(wsgi_app: WebTestAppForCMK) -> None:
    response = wsgi_app.get("/NO_SITE/check_mk/automation.py", status=HTTPStatus.OK)
    assert response.text == "Missing secret for automation command."


def test_options_disabled(wsgi_app: WebTestAppForCMK) -> None:
    # Should be 403 in integration test.
    wsgi_app.options("/", status=HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_pnp_template(wsgi_app: WebTestAppForCMK) -> None:
    # This got removed some time ago and "Not found" pages are 404 now.
    resp = wsgi_app.get("/NO_SITE/check_mk/pnp_template.py", status=HTTPStatus.NOT_FOUND)
    assert "Page not found" in resp.text
    assert "page_menu_bar" in resp.text


def test_ajax_return_401_when_unauthorized(
    wsgi_app: WebTestAppForCMK, with_user: tuple[UserId, str]
) -> None:
    username, _ = with_user

    class MyPage(Page):
        @override
        def page(self, ctx: PageContext) -> None: ...

    page_registry.register(PageEndpoint("my_page", MyPage()))
    URL = "/NO_SITE/check_mk/my_page.py?_ajaxid=0"

    wsgi_app.set_authorization(("Basic", ("unknown_random_dude", "foobazbar")))
    wsgi_app.get(
        URL,
        headers={"Accept": "application/json"},
        status=HTTPStatus.UNAUTHORIZED,
        extra_environ={"REMOTE_USER": str(username)},
    )

    page_registry.unregister("my_page")
