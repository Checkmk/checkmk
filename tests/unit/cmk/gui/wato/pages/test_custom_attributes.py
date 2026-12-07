#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKUserError
from cmk.gui.http import request
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import TransactionManager, transactions
from cmk.gui.wato.pages.custom_attributes import ModeEditCustomHostAttr, ModeEditCustomUserAttr
from cmk.gui.watolib.custom_attributes import load_custom_attrs_from_mk_file


@pytest.fixture(name="new_attribute_request")
def fixture_new_attribute_request(
    with_admin_login: UserId,  # noqa: ARG001  # Unused fixtures are needed for setup side effects
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Patch the class: the "transactions" proxy is not usable outside of the request context
    monkeypatch.setattr(TransactionManager, "check_transaction", lambda self, request: True)  # noqa: ARG005
    request.set_var("title", "My attribute")
    request.set_var("topic", "basic")
    request.set_var("type", "TextAscii")


def _page_context() -> PageContext:
    return PageContext(
        config=active_config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(active_config, all_permissions()),
    )


@pytest.mark.usefixtures("new_attribute_request")
@pytest.mark.parametrize("name", ["customer", "Customer", "alias", "tag_agent"])
def test_new_custom_host_attribute_rejects_reserved_name(name: str, test_edition: Edition) -> None:
    request.set_var("name", name)

    with pytest.raises(MKUserError, match="reserved for internal use") as exc_info:
        ModeEditCustomHostAttr(test_edition, _page_context()).action(active_config)

    assert exc_info.value.varname == "name"
    assert load_custom_attrs_from_mk_file(lock=False)["host"] == []


@pytest.mark.usefixtures("new_attribute_request")
def test_new_custom_host_attribute_accepts_unreserved_name(test_edition: Edition) -> None:
    request.set_var("name", "my_customer")

    ModeEditCustomHostAttr(test_edition, _page_context()).action(active_config)

    assert [a["name"] for a in load_custom_attrs_from_mk_file(lock=False)["host"]] == [
        "my_customer"
    ]


@pytest.mark.usefixtures("new_attribute_request")
def test_new_custom_user_attribute_accepts_reserved_host_attribute_name(
    test_edition: Edition,
) -> None:
    request.set_var("topic", "ident")
    request.set_var("name", "customer")

    ModeEditCustomUserAttr(test_edition, _page_context()).action(active_config)

    assert [a["name"] for a in load_custom_attrs_from_mk_file(lock=False)["user"]] == ["customer"]
