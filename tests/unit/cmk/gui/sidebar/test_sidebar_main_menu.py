#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import dataclasses

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.user import UserId
from cmk.gui import message
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import request
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.session import session
from cmk.gui.sidebar.main_menu import (
    ajax_message_read,
    PageAjaxSidebarChangesMenu,
    PageAjaxSitesAndChanges,
)
from cmk.gui.utils.output_funnel import output_funnel


def _page_context(config: Config) -> PageContext:
    return PageContext(config=config, request=request)


@dataclasses.dataclass
class _EmptyPopout:
    """Stands in for the activation popout payload, which is only asdict()-ed here."""


class _PopoutRecorder:
    """Records which activation id reached the activation layer."""

    def __init__(self) -> None:
        self.activation_ids: list[str | None] = []

    def __call__(self, _sites: object, activation_id: str | None) -> _EmptyPopout:
        self.activation_ids.append(activation_id)
        return _EmptyPopout()


@pytest.mark.parametrize(
    "granted",
    [
        pytest.param("wato.activate", id="activate"),
        pytest.param("wato.see_pending_changes", id="see_pending_changes"),
    ],
)
def test_sites_and_changes_are_served_with_either_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config, granted: str
) -> None:
    recorder = _PopoutRecorder()
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda permission: permission == granted)
        m.setattr(
            "cmk.gui.watolib.activate_changes.ActivateChanges."
            "get_all_data_required_for_activation_popout",
            recorder,
        )
        PageAjaxSitesAndChanges().page(_page_context(load_config))

    assert recorder.activation_ids == [None]


def test_sites_and_changes_need_a_permission_to_see_them(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda permission: False)
        with pytest.raises(MKAuthException):
            PageAjaxSitesAndChanges().page(_page_context(load_config))


def test_pending_changes_count_is_zero_for_a_user_who_may_not_see_them(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda permission: False)
        result = PageAjaxSidebarChangesMenu().page(_page_context(load_config))

    assert result == {"number_of_pending_changes": 0}


def _store_hint_message(user_id: UserId) -> str:
    msg = message.create_message(
        text={"content_type": "text", "content": "Hello"},
        dest=("list", [user_id]),
        methods=["gui_hint"],
    )
    message.send_message(msg, {user_id})
    return msg["id"]


def _stored_message_ids() -> list[str]:
    return [msg["id"] for msg in message.get_gui_messages()]


def test_message_read_rejects_a_request_without_csrf_token(
    with_user_login: UserId, load_config: Config
) -> None:
    msg_id = _store_hint_message(with_user_login)
    request.set_var("id", msg_id)

    with pytest.raises(MKGeneralException, match="No CSRF token received"):
        ajax_message_read(_page_context(load_config))

    assert _stored_message_ids() == [msg_id]


def test_message_read_deletes_with_a_valid_csrf_token(
    with_user_login: UserId, load_config: Config
) -> None:
    msg_id = _store_hint_message(with_user_login)
    request.set_var("id", msg_id)
    request.set_var("_csrf_token", session.session_info.csrf_token)

    with output_funnel.plugged():
        ajax_message_read(_page_context(load_config))
        assert output_funnel.drain() == "OK"

    assert _stored_message_ids() == []
