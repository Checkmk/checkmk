#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for cwz.credentials - never against the real keyring or ~/.netrc."""

import asyncio
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import TracebackType

import pytest
from secretstorage.exceptions import SecretServiceNotAvailableException

from cwz import credentials


class FakeItem:
    """A keyring item: attributes plus secret."""

    def __init__(self, attributes: Mapping[str, str], secret: bytes) -> None:
        """Keeps @attributes and @secret."""
        self.attributes = dict(attributes)
        self.secret = secret

    def get_attributes(self) -> Mapping[str, str]:
        return self.attributes

    def get_secret(self) -> bytes:
        return self.secret


class FakeCollection:
    """The default collection, in memory."""

    def __init__(self) -> None:
        """Starts empty."""
        self.items: list[FakeItem] = []

    def is_locked(self) -> bool:
        return False

    def search_items(self, attributes: Mapping[str, str]) -> Iterator[FakeItem]:
        return (i for i in self.items if attributes.items() <= i.attributes.items())

    def create_item(
        self, *, label: str, attributes: Mapping[str, str], secret: bytes, replace: bool
    ) -> None:
        assert label
        assert replace
        self.items = [i for i in self.items if i.attributes != attributes]
        self.items.append(FakeItem(attributes, secret))


class FakeBus:
    """The D-Bus connection `dbus_init` returns, a context manager doing nothing."""

    def __enter__(self) -> "FakeBus":
        """Opens nothing."""
        return self

    def __exit__(
        self, typ: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        """Closes nothing."""


@pytest.fixture(name="keyring")
def fixture_keyring(monkeypatch: pytest.MonkeyPatch) -> FakeCollection:
    """An in-memory keyring in place of the real one."""
    collection = FakeCollection()
    monkeypatch.setattr(credentials.secretstorage, "dbus_init", FakeBus)
    monkeypatch.setattr(
        credentials.secretstorage, "get_default_collection", lambda _bus: collection
    )
    return collection


@pytest.fixture(name="no_keyring")
def fixture_no_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Secret Service at all, like a container or a headless box."""

    def unavailable() -> None:
        raise SecretServiceNotAvailableException("Environment variable DBUS_SESSION_BUS_ADDRESS")

    monkeypatch.setattr(credentials.secretstorage, "dbus_init", unavailable)


@pytest.fixture(autouse=True)
def _no_netrc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(credentials.Path, "home", lambda: tmp_path)


@pytest.mark.usefixtures("no_keyring")
def test_no_secret_service_means_no_credentials_instead_of_a_traceback() -> None:
    """Without a keyring lookups find nothing and storing says why."""
    assert credentials.credentials_from_keyring("review.example.com") is None
    assert credentials.lookup_secret("calendar") is None
    assert credentials.lookup_credentials(hostname="review.example.com") is None
    with pytest.raises(credentials.CredentialsError):
        credentials.store_secret("calendar", "https://x", label="Calendar")


def test_secrets_round_trip_apart_from_host_credentials(keyring: FakeCollection) -> None:
    """A secret without host and user lives next to credentials, not in their place."""
    credentials.store_credentials("Gerrit", "review.example.com", "me", "token")
    credentials.store_secret("calendar", "https://cal/x.ics", label="Calendar")
    credentials.store_secret("calendar", "https://cal/y.ics", label="Calendar")  # replaces
    assert credentials.lookup_secret("calendar") == "https://cal/y.ics"
    assert credentials.lookup_secret("other") is None
    assert credentials.credentials_from_keyring("review.example.com") == ("me", "token")
    assert [i.attributes for i in keyring.items] == [
        {"server": "review.example.com", "username": "me"},
        {"cwz-secret": "calendar"},
    ]


def test_a_token_only_environment_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A token without user (a Jira PAT) comes from one variable."""
    monkeypatch.setenv("SOME_PAT", "pat-value")
    creds = credentials.lookup_credentials(hostname="jira.example.com", env_vars=(None, "SOME_PAT"))
    assert creds == ("", "pat-value")


@pytest.mark.usefixtures("no_keyring")
def test_a_token_command_comes_before_netrc_and_keyring() -> None:
    """A configured command answers first; one printing nothing counts as no token."""
    command, silent = "echo from-command", "true"
    found = credentials.lookup_credentials(hostname="jira.example.com", token_command=command)
    assert found == ("", "from-command")
    assert credentials.lookup_credentials(hostname="jira.example.com", token_command=silent) is None


def test_a_token_command_does_not_inherit_the_terminal() -> None:
    """Its stdin is closed: a command reading the terminal must not block or steal it."""
    assert credentials.credentials_from_command("cat") is None


def test_an_unset_environment_variable_is_no_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Named variables that are not set mean "not from the environment", not an exit."""
    monkeypatch.delenv("SOME_PAT", raising=False)
    monkeypatch.setenv("SOME_USER", "me")
    assert credentials.credentials_from_env((None, "SOME_PAT")) is None
    assert credentials.credentials_from_env(("SOME_USER", "SOME_PAT")) is None


def test_an_error_inside_the_keyring_block_reaches_the_caller(keyring: FakeCollection) -> None:
    """The context yields once: the caller's SecretStorageException is not swallowed into
    a second yield (contextlib's "generator didn't stop after throw()")."""

    def read_a_locked_item() -> None:
        with credentials._keyring() as collection:  # noqa: SLF001
            assert collection is keyring
            raise SecretServiceNotAvailableException("locked item")

    with pytest.raises(SecretServiceNotAvailableException):
        read_a_locked_item()


@pytest.mark.usefixtures("no_keyring")
def test_the_async_lookup_asks_the_same_sources_without_blocking() -> None:
    """alookup_credentials runs the token command as a subprocess of the event loop."""
    command = "echo tok"
    found = asyncio.run(
        credentials.alookup_credentials(hostname="jira.example.com", token_command=command)
    )
    assert found == ("", "tok")
    assert asyncio.run(credentials.alookup_credentials(hostname="jira.example.com")) is None
    assert asyncio.run(credentials.acredentials_from_command("cat")) is None  # stdin closed


def test_a_slow_token_command_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the timeout the command yields no token and is not left running."""
    monkeypatch.setattr(credentials, "TOKEN_COMMAND_TIMEOUT", 0.1)
    assert asyncio.run(credentials.acredentials_from_command("sleep 5; echo late")) is None


@pytest.mark.usefixtures("keyring")
def test_a_stored_token_without_user_is_found() -> None:
    """A PAT stored with username '' (the TUI dialog's token-only form) comes back."""
    credentials.store_credentials("Jira", "jira.example.com", "", "pat")
    assert credentials.credentials_from_keyring("jira.example.com") == ("", "pat")


def test_a_token_command_runs_in_its_own_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """`zsh -ic ...` on the caller's tty took its foreground process group and left a TUI
    a background job that quit on its next read; its own session prevents that."""
    seen: dict[str, object] = {}

    class Done:
        stdout = "tok\n"

    def fake_run(_command: str, **kwargs: object) -> Done:
        seen.update(kwargs)
        return Done()

    monkeypatch.setattr(credentials.subprocess, "run", fake_run)
    assert credentials.credentials_from_command("zsh -ic 'print $PAT'") == "tok"
    assert seen["stdin"] is credentials.subprocess.DEVNULL
    assert seen["start_new_session"] is True
