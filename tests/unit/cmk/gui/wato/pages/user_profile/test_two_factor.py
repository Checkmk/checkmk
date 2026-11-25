#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json

import pytest
from bs4 import BeautifulSoup

from cmk.ccc.version import Edition
from cmk.crypto.password_hashing import PasswordHash
from cmk.gui.config import Config
from cmk.gui.http import request
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.userdb.store import save_two_factor_credentials
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.wato.pages.user_profile.two_factor import UserTwoFactorOverview
from tests.testlib.unit.gui.web_test_app import CmkTestResponse, WebTestAppForCMK


@pytest.mark.usefixtures(
    "request_context", "with_user_login", "patch_theme", "stub_user_menu_quick_entries"
)
def test_overview_offers_invalidating_backup_codes_via_confirm_dialog(
    test_edition: Edition, config: Config
) -> None:
    assert user.id is not None
    save_two_factor_credentials(
        user.id,
        {
            "webauthn_credentials": {},
            "backup_codes": [
                PasswordHash("$2y$12$Dyu8ToMAk7lhiyuRUNUZbuCBo6KtK08H0rCqoWl6nZHWCoE9u0ys.")
            ],
            "totp_credentials": {},
        },
    )

    with output_funnel.plugged():
        UserTwoFactorOverview(test_edition).page(
            PageContext(
                config=config,
                request=request,
                transactions=transactions,
                session=session,
                user_permissions=UserPermissions.from_config(config, all_permissions()),
            )
        )
        rendered = "".join(output_funnel.drain())

    button = BeautifulSoup(rendered, "html.parser").find(
        "input", attrs={"name": "invalidate_codes"}
    )
    assert button is not None
    assert button.get("onclick") is None
    assert button["data-cmk_on_click"] == "confirm_link"
    assert "_delete_codes=" in json.loads(str(button["data-cmk_on_click_arguments"]))["url"]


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


@pytest.mark.usefixtures("patch_theme", "stub_user_menu_quick_entries")
def test_totp_registration_shows_a_new_secret_on_each_visit(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    first = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)
    second = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    assert _shown_secret(first) != _shown_secret(second)


@pytest.mark.usefixtures("patch_theme", "stub_user_menu_quick_entries")
def test_totp_registration_keeps_the_secret_after_an_invalid_code(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    form = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    response = _submit(logged_in_wsgi_app, form, auth_code="invalid")

    assert _shown_secret(response) == _shown_secret(form)


@pytest.mark.usefixtures("patch_theme", "stub_user_menu_quick_entries")
def test_totp_registration_ignores_a_secret_passed_in_the_url(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    planted = "AAAAAAAAAAAAAAAA"

    response = logged_in_wsgi_app.get(f"{_REGISTER_TOTP_URL}?_totp_secret={planted}")

    assert _shown_secret(response) != planted


@pytest.mark.usefixtures("patch_theme", "stub_user_menu_quick_entries")
def test_totp_registration_reports_a_malformed_secret_as_user_error(
    logged_in_wsgi_app: WebTestAppForCMK,
) -> None:
    form = logged_in_wsgi_app.get(_REGISTER_TOTP_URL)

    response = _submit(logged_in_wsgi_app, form, _totp_secret="not base32!", auth_code="123456")

    assert "Invalid secret" in response.text
    assert _shown_secret(response)
