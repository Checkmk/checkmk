#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Sequence
from typing import cast

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.user import UserId
from cmk.gui import message
from cmk.gui.config import Config
from cmk.gui.exceptions import MKUserError
from cmk.gui.http import request
from cmk.gui.message import Message, MessageMethod
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.user_message.user_message import (
    AjaxUserMessageAction,
    show_message_actions,
    show_user_messages,
)
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from tests.unit.cmk.gui.compare_html import click_handling


def _message(msg_id: str, timestamp: int, **extra: object) -> Message:
    # Cast because the point of these tests is a stored message that does NOT
    # carry every key the TypedDict promises.
    return cast(
        Message,
        {
            "id": msg_id,
            "time": timestamp,
            "text": {"content_type": "text", "content": f"content of {msg_id}"},
            "dest": ("all",),
            "methods": ["gui_hint"],
            "valid_till": None,
            "acknowledged": False,
            **extra,
        },
    )


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_show_user_messages_with_message_lacking_the_security_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A message stored before the security flag existed has no "security" key at all,
    # while a newer one does. Sorting the two together must still work.
    messages = [
        _message("legacy", 100),
        _message("recent", 200, security=True),
    ]
    monkeypatch.setattr(message, "get_gui_messages", lambda *_a, **_kw: messages)

    with output_funnel.plugged():
        show_user_messages()
        rendered = "".join(output_funnel.drain())

    assert "content of legacy" in rendered
    assert "content of recent" in rendered


@pytest.mark.usefixtures("request_context", "patch_theme")
def test_message_actions_acknowledge_and_delete_by_click_actions() -> None:
    with output_funnel.plugged():
        show_message_actions("gui_hint", "msg-1", is_acknowledged=False, must_expire=False)
        code = output_funnel.drain()

    assert click_handling(code, "a:nth-of-type(1)") == (
        None,
        "user_message_acknowledge",
        {"id": "msg-1"},
    )
    assert click_handling(code, "a:nth-of-type(2)") == (
        None,
        "user_message_delete",
        {"id": "msg-1", "reload": "true"},
    )


def _page_context(config: Config) -> PageContext:
    return PageContext(
        config=config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(config, all_permissions()),
    )


def _store_message(
    user_id: UserId,
    *,
    security: bool = False,
    methods: Sequence[MessageMethod] = ("gui_hint",),
) -> str:
    msg = message.create_message(
        text={"content_type": "text", "content": "Hello"},
        dest=("list", [user_id]),
        methods=methods,
        security=security,
    )
    message.send_message(msg, {user_id})
    return msg["id"]


def _request_action(**body: str) -> None:
    request.set_var("request", json.dumps(body))


def test_user_message_action_rejects_a_request_without_csrf_token(
    with_user_login: UserId, load_config: Config
) -> None:
    msg_id = _store_message(with_user_login)
    _request_action(action_type="delete", msg_id=msg_id)

    with pytest.raises(MKGeneralException, match="No CSRF token received"):
        AjaxUserMessageAction().page(_page_context(load_config))

    assert [msg["id"] for msg in message.get_gui_messages()] == [msg_id]


def test_user_message_action_does_not_acknowledge_all_messages_without_an_id(
    with_user_login: UserId, load_config: Config
) -> None:
    _store_message(with_user_login, security=True)
    _request_action(action_type="acknowledge", _csrf_token=session.session_info.csrf_token)

    with pytest.raises(MKUserError):
        AjaxUserMessageAction().page(_page_context(load_config))

    assert [msg["acknowledged"] for msg in message.get_gui_messages()] == [False]


def test_user_message_action_deletes_with_the_csrf_token_in_the_body(
    with_user_login: UserId, load_config: Config
) -> None:
    msg_id = _store_message(with_user_login)
    _request_action(
        action_type="delete", msg_id=msg_id, _csrf_token=session.session_info.csrf_token
    )

    AjaxUserMessageAction().page(_page_context(load_config))

    assert message.get_gui_messages() == []


def test_user_message_action_delete_keeps_a_popup_message_as_hint(
    with_user_login: UserId, load_config: Config
) -> None:
    msg_id = _store_message(with_user_login, methods=("gui_popup", "gui_hint"))
    _request_action(
        action_type="delete", msg_id=msg_id, _csrf_token=session.session_info.csrf_token
    )

    AjaxUserMessageAction().page(_page_context(load_config))

    assert [(msg["id"], msg["methods"]) for msg in message.get_gui_messages()] == [
        (msg_id, ["gui_hint"])
    ]


def test_acknowledge_gui_message_acknowledges_only_that_message(
    with_user_login: UserId,
) -> None:
    msg_id = _store_message(with_user_login)
    other_id = _store_message(with_user_login, security=True)

    message.acknowledge_gui_message(msg_id)

    assert {msg["id"]: msg["acknowledged"] for msg in message.get_gui_messages()} == {
        msg_id: True,
        other_id: False,
    }


def test_acknowledge_all_gui_messages_includes_security_messages(
    with_user_login: UserId,
) -> None:
    _store_message(with_user_login)
    _store_message(with_user_login, security=True)

    message.acknowledge_all_gui_messages()

    assert [msg["acknowledged"] for msg in message.get_gui_messages()] == [True, True]
