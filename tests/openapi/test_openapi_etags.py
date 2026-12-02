#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from http import HTTPStatus

import pytest

from tests.testlib.unit.gui.web_test_app import SetConfig, WebTestAppForCMK
from tests.testlib.unit.rest_api_client import ClientRegistry


@pytest.fixture(scope="function", name="etags_off")
def etags_off_fixture(
    aut_user_auth_wsgi_app: WebTestAppForCMK,  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    set_config: SetConfig,
) -> Iterator[None]:
    with set_config(rest_api_etag_locking=False):
        yield


@pytest.mark.usefixtures("with_host")
def test_openapi_etag_disabled(
    base: str, set_config: SetConfig, aut_user_auth_wsgi_app: WebTestAppForCMK
) -> None:
    with set_config(rest_api_etag_locking=False):
        resp = aut_user_auth_wsgi_app.call_method(
            "get",
            base + "/objects/host_config/example.com",
            headers={"Accept": "application/json"},
            status=HTTPStatus.OK,
        )

        aut_user_auth_wsgi_app.follow_link(
            resp,
            ".../update",
            headers={"Accept": "application/json"},
            status=HTTPStatus.OK,
            params='{"attributes": {"ipaddress": "127.0.0.1"}}',
            content_type="application/json",
        )


@pytest.mark.usefixtures("with_host")
def test_openapi_etag_enabled(aut_user_auth_wsgi_app: WebTestAppForCMK) -> None:
    base = "/NO_SITE/check_mk/api/1.0"

    resp = aut_user_auth_wsgi_app.call_method(
        "get",
        base + "/objects/host_config/example.com",
        headers={"Accept": "application/json"},
        status=HTTPStatus.OK,
    )

    aut_user_auth_wsgi_app.follow_link(
        resp,
        ".../update",
        status=HTTPStatus.PRECONDITION_REQUIRED,
        headers={"Accept": "application/json"},
        params='{"attributes": {"ipaddress": "127.0.0.1"}}',
        content_type="application/json",
    )
    aut_user_auth_wsgi_app.follow_link(
        resp,
        ".../update",
        status=HTTPStatus.PRECONDITION_FAILED,
        headers={"If-Match": "foo", "Accept": "application/json"},
        params="{}",
        content_type="application/json",
    )

    resp = aut_user_auth_wsgi_app.follow_link(
        resp,
        ".../update",
        status=HTTPStatus.OK,
        params='{"attributes": {"ipaddress": "127.0.0.1"}}',
        headers={"If-Match": resp.headers["ETag"], "Accept": "application/json"},
        content_type="application/json",
    )
    assert ("ipaddress", "127.0.0.1") in list(resp.json["extensions"]["attributes"].items())


@pytest.mark.usefixtures("with_host")
def test_openapi_etag_mismatch_detail_has_no_object_repr(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.edit(
        "example.com",
        update_attributes={"alias": "example"},
        etag="invalid_etag",
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.PRECONDITION_FAILED)
    assert "object at 0x" not in resp.json["detail"]


def test_openapi_etag_mismatch_detail_does_not_name_the_expected_etag(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="foobar", folder="/")
    expected_etag = clients.ActivateChanges.list_pending_changes().headers["ETag"].strip('"')

    resp = clients.ActivateChanges.activate_changes(etag="invalid_etag", expect_ok=False)

    resp.assert_status_code(HTTPStatus.PRECONDITION_FAILED)
    assert expected_etag not in resp.json["detail"]


def test_openapi_etag_root_folder_regression(clients: ClientRegistry) -> None:
    """Werkzeug generates ETags on its own if we don't set them ourselves. Since we can't turn
    that off, this tests that the ETag of the root folder is one we created ourselves."""
    resp = clients.Folder.get("~")
    assert len(resp.headers["ETag"]) == 66

    clients.Folder.edit("~", title="blablabla")
