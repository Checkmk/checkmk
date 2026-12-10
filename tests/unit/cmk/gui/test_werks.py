#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import request
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.werks import PageAjaxSidebarGetUnackIncompWerks


def _page_context(config: Config) -> PageContext:
    return PageContext(
        config=config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(config, all_permissions()),
    )


def test_unack_werks_needs_the_acknowledge_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.werks.may_acknowledge", lambda: False)
        with pytest.raises(MKAuthException):
            PageAjaxSidebarGetUnackIncompWerks().page(_page_context(load_config))


@pytest.mark.parametrize(
    "count,expected_tooltip",
    [
        pytest.param(1, "1 unacknowledged incompatible Werk", id="singular"),
        pytest.param(3, "3 unacknowledged incompatible Werks", id="plural"),
        pytest.param(0, "0 unacknowledged incompatible Werks", id="zero_is_plural"),
    ],
)
def test_unack_werks_tooltip_is_pluralized(
    monkeypatch: pytest.MonkeyPatch, load_config: Config, count: int, expected_tooltip: str
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.werks.may_acknowledge", lambda: True)
        m.setattr("cmk.gui.werks.num_unacknowledged_incompatible_werks", lambda: count)
        result = PageAjaxSidebarGetUnackIncompWerks().page(_page_context(load_config))

    assert isinstance(result, dict)
    assert result["count"] == count
    assert result["tooltip"] == expected_tooltip
