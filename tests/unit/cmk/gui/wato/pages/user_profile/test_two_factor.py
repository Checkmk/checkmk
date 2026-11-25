#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest
from bs4 import BeautifulSoup

from tests.unit.cmk.web_test_app import CmkTestResponse, WebTestAppForCMK

_REGISTER_TOTP_URL = "/NO_SITE/check_mk/user_totp_register.py"


def _shown_secret(response: CmkTestResponse) -> str:
    secret = BeautifulSoup(response.text, "html.parser").select_one("a.copy_to_clipboard span")
    assert secret is not None
    return secret.text


def _submit(app: WebTestAppForCMK, response: CmkTestResponse, **fields: str) -> CmkTestResponse:
    form = BeautifulSoup(response.text, "html.parser").find("form", attrs={"name": "register_totp"})
    assert form is not None
    inputs = {i["name"]: i.get("value", "") for i in form.find_all("input") if i.get("name")}
    return app.post(_REGISTER_TOTP_URL, data={**inputs, **fields})


@pytest.mark.usefixtures("patch_theme", "is_licensed")
def test_totp_registration_shows_a_new_secret_on_each_visit(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    first = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)
    second = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    assert _shown_secret(first) != _shown_secret(second)


@pytest.mark.usefixtures("patch_theme", "is_licensed")
def test_totp_registration_keeps_the_secret_after_an_invalid_code(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    form = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    response = _submit(logged_in_wsgi_app, form, auth_code="invalid")

    assert _shown_secret(response) == _shown_secret(form)


@pytest.mark.usefixtures("patch_theme", "is_licensed")
def test_totp_registration_ignores_a_secret_passed_in_the_url(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    planted = "AAAAAAAAAAAAAAAA"

    response = logged_in_wsgi_app.get(f"{_REGISTER_TOTP_URL}?_totp_secret={planted}")

    assert _shown_secret(response) != planted


@pytest.mark.usefixtures("patch_theme", "is_licensed")
def test_totp_registration_reports_a_malformed_secret_as_user_error(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    form = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    response = _submit(logged_in_wsgi_app, form, _totp_secret="not base32!", auth_code="123456")

    assert "Invalid secret" in response.text
    assert _shown_secret(response)
