#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.exceptions import MKGeneralException

from cmk.utils.user import UserId

from cmk.gui import message
from cmk.gui.http import request
from cmk.gui.session import session
from cmk.gui.sidebar.main_menu import ajax_message_read
from cmk.gui.utils.output_funnel import output_funnel


def _store_hint_message(user_id: UserId) -> str:
    message.save_gui_messages(
        [
            message.Message(
                text=message.MessageText(content_type="text", content="Hello"),
                dest=("list", [user_id]),
                methods=["gui_hint"],
                valid_till=None,
                id="msg-1",
                time=0,
                security=False,
                acknowledged=False,
            )
        ],
        user_id,
    )
    return "msg-1"


def _stored_message_ids() -> list[str]:
    return [msg["id"] for msg in message.get_gui_messages()]


def test_message_read_rejects_a_request_without_csrf_token(with_user_login: UserId) -> None:
    msg_id = _store_hint_message(with_user_login)
    request.set_var("id", msg_id)

    with pytest.raises(MKGeneralException, match="No CSRF token received"):
        ajax_message_read()

    assert _stored_message_ids() == [msg_id]


def test_message_read_deletes_with_a_valid_csrf_token(with_user_login: UserId) -> None:
    msg_id = _store_hint_message(with_user_login)
    request.set_var("id", msg_id)
    request.set_var("_csrf_token", session.session_info.csrf_token)

    with output_funnel.plugged():
        ajax_message_read()
        assert output_funnel.drain() == "OK"

    assert _stored_message_ids() == []
