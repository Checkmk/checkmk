#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-override"
# mypy: disable-error-code="unused-awaitable"

"""A Textual dialog asking for a service's credentials - the TUI end of
`cmk_dev_lib.credentials.credentials.CredentialPrompt` (see `aresolve_credentials`).
"""

from cmk_dev_lib.credentials.credentials import Credentials
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label


class CredentialsDialog(ModalScreen[None | tuple[Credentials, bool]]):
    """Modal dialog prompting for a service's username and API token.

    Dismisses with `((username, token), store_in_keyring)` on confirmation or `None` when
    cancelled, so it can be used as a `cmk_dev_lib.credentials.credentials.CredentialPrompt` via `push_screen_wait`.
    """

    DEFAULT_CSS = """
    CredentialsDialog {
        align: center middle;
    }
    #cred-dialog {
        width: 74;
        height: auto;
        padding: 1 2;
        border: thick $primary;
        background: $surface;
    }
    #cred-title {
        text-style: bold;
        width: 100%;
    }
    #cred-hint {
        text-style: italic;
        width: 100%;
        margin-bottom: 1;
    }
    #cred-dialog Input {
        margin-bottom: 1;
    }
    #cred-store {
        margin-bottom: 1;
    }
    #cred-buttons {
        height: auto;
        align-horizontal: right;
    }
    #cred-buttons Button {
        margin-left: 2;
    }
    """

    def __init__(
        self,
        service: str,
        token_hint: str,
        store_default: bool = False,
        *,
        token_only: bool = False,
    ) -> None:
        """@token_only is for a token without user (a Jira personal access token): no
        username field, the username is ''."""
        super().__init__()
        self._service = service
        self._token_hint = token_hint
        self._store_default = store_default
        self._token_only = token_only

    def compose(self) -> ComposeResult:
        with Vertical(id="cred-dialog"):
            yield Label(f"Credentials required for {self._service}", id="cred-title")
            yield Label(f"Get a token at {self._token_hint}", id="cred-hint")
            if not self._token_only:
                yield Input(placeholder="username", id="cred-username")
            yield Input(placeholder="API token", password=True, id="cred-token")
            yield Checkbox("Store in keyring", value=self._store_default, id="cred-store")
            with Horizontal(id="cred-buttons"):
                yield Button("Cancel", id="cred-cancel")
                yield Button("Connect", variant="primary", id="cred-connect")

    def on_mount(self) -> None:
        """Focuses the first field."""
        self.query_one("#cred-token" if self._token_only else "#cred-username", Input).focus()

    def _submit(self) -> None:
        username = "" if self._token_only else self.query_one("#cred-username", Input).value.strip()
        token = self.query_one("#cred-token", Input).value.strip()
        if token and (username or self._token_only):
            store = self.query_one("#cred-store", Checkbox).value
            self.dismiss(((username, token), store))

    @on(Button.Pressed, "#cred-connect")
    def _on_connect(self, _event: Button.Pressed) -> None:
        self._submit()

    @on(Button.Pressed, "#cred-cancel")
    def _on_cancel(self, _event: Button.Pressed) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def _on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()
