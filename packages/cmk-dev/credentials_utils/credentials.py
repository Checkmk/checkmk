#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Shared credential resolution for remote service clients (Gerrit, Jenkins, ...).

Resolves a `(username, token)` pair for a remote service by trying, in order:
environment variables, a token command, `~/.netrc`, a running secret service (e.g.
GNOME keyring) and finally an interactive prompt (optionally storing the result in
the keyring). Secrets that belong to no host and user (e.g. a calendar feed URL) are
kept in the same keyring via `store_secret` / `lookup_secret`.
"""

import asyncio
import getpass
import logging
import netrc
import os
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, ExitStack, suppress
from pathlib import Path
from urllib.parse import urlparse

import secretstorage
from jeepney.wrappers import DBusErrorResponse
from secretstorage.collection import Collection
from secretstorage.exceptions import SecretStorageException

Credentials = tuple[str, str]
_TOKEN_COMMAND_TIMEOUT = 30  # seconds; a password manager may wait for an unlock

# An async prompt obtaining credentials for a service. Called with
# `(service, token_hint, store_default)` and returns `((username, token), store_in_keyring)`,
# or None if the user cancelled. Used to plug a TUI dialog into `aresolve_credentials`.
CredentialPrompt = Callable[[str, str, bool], Awaitable[tuple[Credentials, bool] | None]]


class CredentialsError(RuntimeError):
    """Raised when credentials could not be obtained (e.g. the user cancelled a prompt)."""


def _log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.credentials")


def credentials_from_env(env_vars: tuple[str | None, str] | None) -> Credentials | None:
    """Returns credentials from the named environment variables @env_vars=(username, token),
    or None when one of them is not set. A username variable of None is for a token without
    user (e.g. a Jira PAT): the username is then ''."""
    if env_vars is None:
        return None
    username_var, token_var = env_vars
    try:
        return (os.environ[username_var] if username_var else ""), os.environ[token_var]
    except KeyError as exc:
        # astrein: disable=logging-named-placeholder
        _log().debug("no credentials from the environment: %s is not set", exc)
        return None


def credentials_from_netrc(hostname: str) -> Credentials | None:
    """Read credentials for @hostname from ~/.netrc"""
    with suppress(FileNotFoundError):
        if credentials := netrc.netrc((Path.home() / ".netrc").as_posix()).authenticators(hostname):
            return str(credentials[0]), str(credentials[2])
    return None


def credentials_from_command(command: str | None) -> str | None:
    """Returns the token a shell @command prints (e.g. a password manager's CLI), or None.

    The command runs detached from the caller's terminal (no stdin, own session): the
    typical one is an interactive shell (`zsh -ic 'print $TOKEN'`), and started on a TUI's
    terminal it grabs the foreground process group, which leaves the TUI a background job
    that dies on its next read. For an event loop use `acredentials_from_command`."""
    if not command:
        return None
    try:
        token = subprocess.run(  # noqa: S602 - the user configures the command
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=_TOKEN_COMMAND_TIMEOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        # astrein: disable=logging-named-placeholder
        _log().warning("token command failed: %s", exc)
        return None
    return token or None


async def acredentials_from_command(command: str | None) -> str | None:
    """`credentials_from_command` without blocking the event loop; cancelled or timed out,
    the command and whatever it started are killed rather than left behind."""
    if not command:
        return None
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        # astrein: disable=logging-named-placeholder
        _log().warning("token command failed: %s", exc)
        return None
    try:
        async with asyncio.timeout(_TOKEN_COMMAND_TIMEOUT):
            stdout, _ = await process.communicate()
    except TimeoutError:
        # astrein: disable=logging-named-placeholder
        _log().warning("token command timed out after %ss", _TOKEN_COMMAND_TIMEOUT)
        return None
    finally:
        if process.returncode is None:  # the whole session: a shell's children hold stdout
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    return stdout.decode(errors="replace").strip() or None


@contextmanager
def _keyring() -> Iterator[Collection | None]:
    """The unlocked default collection of the running secret service, or None when there is
    none (no D-Bus session, no Secret Service, no default collection, unlock dismissed).
    Errors raised in the caller's `with` body are the caller's: only opening is guarded."""
    with ExitStack() as stack:
        try:
            bus = stack.enter_context(secretstorage.dbus_init())
            collection = secretstorage.get_default_collection(bus)
            if collection.is_locked():
                collection.unlock()
            usable = None if collection.is_locked() else collection
        except (SecretStorageException, DBusErrorResponse) as exc:
            # astrein: disable=logging-named-placeholder
            _log().debug("no usable keyring: %s", exc)
            usable = None
        yield usable


def credentials_from_keyring(hostname: str) -> Credentials | None:
    """Returns credentials for @hostname from a running secret service (e.g. GNOME keyring).
    Returns None if the keyring is unavailable or no matching entry exists for the given host.
    """
    # astrein: disable=logging-named-placeholder
    _log().debug("try to retrieve credentials from keyring for %s", hostname)
    with _keyring() as collection:
        for item in collection.search_items({"server": hostname}) if collection else ():
            attrs = item.get_attributes()
            if password := item.get_secret().decode():  # a token may have no user (a PAT)
                return str(attrs.get("username") or attrs.get("user") or ""), password
    return None


def lookup_secret(name: str) -> str | None:
    """Returns the secret stored under @name by `store_secret`, or None (also without keyring)."""
    with _keyring() as collection:
        for item in collection.search_items({"cwz-secret": name}) if collection else ():
            if secret := item.get_secret().decode():
                return secret
    return None


def store_secret(name: str, secret: str, *, label: str) -> None:
    """Stores @secret under @name in the keyring. Raises CredentialsError without one."""
    with _keyring() as collection:
        if collection is None:
            raise CredentialsError("no usable keyring (Secret Service) to store the secret in")
        collection.create_item(
            label=label, attributes={"cwz-secret": name}, secret=secret.encode(), replace=True
        )
        # astrein: disable=logging-named-placeholder
        _log().debug("stored secret %s in keyring", name)


def credentials_from_interactive(service: str, token_hint: str) -> Credentials:
    """Prompt the user interactively for credentials for @service."""
    username = input(f"{service} username: ").strip()
    password = getpass.getpass(f"HTTP token (get at {token_hint}): ")
    return username, password


def store_credentials(service: str, hostname: str, username: str, password: str) -> None:
    """Stores credentials for @hostname using a running secret service (e.g. GNOME keyring).
    Raises CredentialsError when there is none."""
    with _keyring() as collection:
        if collection is None:
            raise CredentialsError("no usable keyring (Secret Service) to store credentials in")
        collection.create_item(
            label=f"{service} ({hostname})",
            attributes={"server": hostname, "username": username},
            secret=password.encode(),
            replace=True,
        )
        # astrein: disable=logging-named-placeholder
        _log().debug("stored credentials for %s in keyring", hostname)


def lookup_credentials(
    *,
    hostname: str,
    env_vars: tuple[str | None, str] | None = None,
    token_command: str | None = None,
) -> Credentials | None:
    """Tries the non-interactive credential sources for @hostname in order: environment
    variables (@env_vars), a @token_command (token only, username ''), ~/.netrc and the
    secret-service keyring. Returns None if none of them yields credentials.
    """
    if (creds := credentials_from_env(env_vars)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from environment for %s", hostname)
        return creds
    if (token := credentials_from_command(token_command)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using the token command for %s", hostname)
        return "", token
    if (creds := credentials_from_netrc(hostname)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from .netrc for %s", hostname)
        return creds
    if (creds := credentials_from_keyring(hostname)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from keyring for %s", hostname)
        return creds
    return None


async def alookup_credentials(
    *,
    hostname: str,
    env_vars: tuple[str | None, str] | None = None,
    token_command: str | None = None,
) -> Credentials | None:
    """`lookup_credentials` for an event loop: the token command runs as a subprocess of
    the loop, the keyring's D-Bus round trip (maybe an unlock prompt) in a thread."""
    if (creds := credentials_from_env(env_vars)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from environment for %s", hostname)
        return creds
    if (token := await acredentials_from_command(token_command)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using the token command for %s", hostname)
        return "", token
    if (creds := credentials_from_netrc(hostname)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from .netrc for %s", hostname)
        return creds
    if (creds := await asyncio.to_thread(credentials_from_keyring, hostname)) is not None:
        # astrein: disable=logging-named-placeholder
        _log().debug("using credentials from keyring for %s", hostname)
        return creds
    return None


def resolve_credentials(
    *,
    service: str,
    url: str,
    env_vars: tuple[str | None, str] | None = None,
    token_command: str | None = None,
    store: bool = False,
    token_hint: str | None = None,
) -> Credentials:
    """Resolve `(username, token)` for @service reachable at @url.

    Tries the non-interactive sources (environment variables @env_vars, ~/.netrc, keyring)
    and falls back to a terminal prompt. When @store is set (or the user opts in interactively)
    freshly entered credentials are written to the keyring. For TUI applications use
    `aresolve_credentials`, which obtains missing credentials via an injected prompt instead.
    """
    hostname = urlparse(url).netloc
    if (
        creds := lookup_credentials(
            hostname=hostname, env_vars=env_vars, token_command=token_command
        )
    ) is not None:
        return creds

    for line in (
        f"No credentials found to access the {service} instance at {url}.",
        "You may provide them via environment variables or the keyring.",
        f"Get a token at {token_hint or url}",
    ):
        print(line, file=sys.stderr)

    if not sys.stdout.isatty():
        raise SystemExit(1)

    print("\nEnter credentials interactively and optionally store them in the keyring:")
    creds = credentials_from_interactive(service, token_hint or url)
    if not store:
        store = input("Store in keyring? [y/N] ").strip().lower() == "y"

    if store:
        store_credentials(service, hostname, *creds)

    return creds


async def aresolve_credentials(
    *,
    service: str,
    url: str,
    prompt: CredentialPrompt,
    env_vars: tuple[str | None, str] | None = None,
    token_command: str | None = None,
    store: bool = False,
    token_hint: str | None = None,
) -> Credentials:
    """Async counterpart to `resolve_credentials` for interactive UIs (e.g. a TUI).

    Tries the non-interactive sources (environment, ~/.netrc, keyring) and, if none match,
    awaits @prompt to obtain credentials (e.g. via a dialog), passing @store as the default
    for the prompt's "store in keyring" choice. Freshly entered credentials are stored in the
    keyring when the prompt requests it. Raises `CredentialsError` if @prompt yields nothing
    (e.g. the user cancelled).
    """
    hostname = urlparse(url).netloc
    if (
        creds := await alookup_credentials(
            hostname=hostname, env_vars=env_vars, token_command=token_command
        )
    ) is not None:
        return creds

    if (result := await prompt(service, token_hint or url, store)) is None:
        raise CredentialsError(f"No credentials provided for {service} at {url}")

    creds, store = result
    if store:
        await asyncio.to_thread(store_credentials, service, hostname, *creds)

    return creds
