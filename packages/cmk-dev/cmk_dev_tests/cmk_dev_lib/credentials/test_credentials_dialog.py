#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="unused-awaitable"

"""Tests for cmk_dev_lib.credentials.dialog, headless."""

import asyncio

from cmk_dev_lib.credentials.credentials import Credentials
from cmk_dev_lib.credentials.dialog import CredentialsDialog
from textual.app import App
from textual.widgets import Input


def _answer(dialog: CredentialsDialog, **fields: str) -> tuple[Credentials, bool] | None:
    """What @dialog dismisses with after typing @fields (by id) and pressing Enter."""
    answers: list[tuple[Credentials, bool] | None] = []

    async def scenario() -> None:
        app: App[None] = App()
        async with app.run_test() as pilot:
            app.push_screen(dialog, answers.append)
            await pilot.pause()
            for field, text in fields.items():
                dialog.query_one(f"#{field}", Input).value = text
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    return answers[0] if answers else None


def test_user_and_token() -> None:
    """Both fields make the credentials; the keyring choice comes along."""
    dialog = CredentialsDialog("Gerrit", "https://x", store_default=True)
    assert _answer(dialog, **{"cred-username": "me", "cred-token": "t"}) == (("me", "t"), True)


def test_a_token_without_user() -> None:
    """token_only has no username field and answers with username ''."""
    dialog = CredentialsDialog("Jira", "https://x", token_only=True)
    assert _answer(dialog, **{"cred-token": "pat"}) == (("", "pat"), False)
