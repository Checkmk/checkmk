#!/usr/bin/env python3
"""Shared credential resolution for remote service clients (Gerrit, Jenkins, ...).

Resolves a `(username, token)` pair for a remote service by trying, in order:
environment variables, `~/.netrc`, a running secret service (e.g. GNOME keyring)
and finally an interactive prompt (optionally storing the result in the keyring).

Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

import getpass
import logging
import netrc
import os
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlparse

import secretstorage

Credentials = tuple[str, str]

# An async prompt obtaining credentials for a service. Called with
# `(service, token_hint, store_default)` and returns `((username, token), store_in_keyring)`,
# or None if the user cancelled. Used to plug a TUI dialog into `aresolve_credentials`.
CredentialPrompt = Callable[[str, str, bool], Awaitable[None | tuple[Credentials, bool]]]


class CredentialsError(RuntimeError):
    """Raised when credentials could not be obtained (e.g. the user cancelled a prompt)."""


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.credentials")


def credentials_from_env(env_vars: None | tuple[str, str]) -> None | Credentials:
    """Returns credentials from the named environment variables @env_vars=(username, token)"""
    if env_vars is None:
        return None
    username_var, token_var = env_vars
    try:
        return os.environ[username_var], os.environ[token_var]
    except KeyError as exc:
        print(
            f"You provided credentials via environment variables, but one or both are missing: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


def credentials_from_netrc(hostname: str) -> None | Credentials:
    """Read credentials for @hostname from ~/.netrc"""
    with suppress(FileNotFoundError):
        if credentials := netrc.netrc((Path.home() / ".netrc").as_posix()).authenticators(hostname):
            return str(credentials[0]), str(credentials[2])
    return None


def credentials_from_keyring(hostname: str) -> None | Credentials:
    """Returns credentials for @hostname from a running secret service (e.g. GNOME keyring).
    Returns None if the keyring is unavailable or no matching entry exists for the given host.
    """
    log().debug("try to retrieve credentials from keyring for %s", hostname)
    with secretstorage.dbus_init() as bus:
        collection = secretstorage.get_default_collection(bus)
        if collection.is_locked():
            collection.unlock()
        for item in collection.search_items({"server": hostname}):
            attrs = item.get_attributes()
            if (username := attrs.get("username") or attrs.get("user") or "") and (
                password := item.get_secret().decode()
            ):
                return str(username), password
    return None


def credentials_from_interactive(service: str, token_hint: str) -> Credentials:
    """Prompt the user interactively for credentials for @service."""
    username = input(f"{service} username: ").strip()
    password = getpass.getpass(f"HTTP token (get at {token_hint}): ")
    return username, password


def store_credentials(service: str, hostname: str, username: str, password: str) -> None:
    """Stores credentials for @hostname using a running secret service (e.g. GNOME keyring)."""
    with secretstorage.dbus_init() as bus:
        collection = secretstorage.get_default_collection(bus)
        if collection.is_locked():
            collection.unlock()
        collection.create_item(
            label=f"{service} ({hostname})",
            attributes={"server": hostname, "username": username},
            secret=password.encode(),
            replace=True,
        )
        log().debug("stored credentials for %s in keyring", hostname)


def lookup_credentials(
    *, hostname: str, env_vars: None | tuple[str, str] = None
) -> None | Credentials:
    """Tries the non-interactive credential sources for @hostname in order: environment
    variables (@env_vars), ~/.netrc and the secret-service keyring. Returns None if none
    of them yields credentials.
    """
    if (creds := credentials_from_env(env_vars)) is not None:
        log().debug("using credentials from environment for %s", hostname)
        return creds
    if (creds := credentials_from_netrc(hostname)) is not None:
        log().debug("using credentials from .netrc for %s", hostname)
        return creds
    if (creds := credentials_from_keyring(hostname)) is not None:
        log().debug("using credentials from keyring for %s", hostname)
        return creds
    return None


def resolve_credentials(
    *,
    service: str,
    url: str,
    env_vars: None | tuple[str, str] = None,
    store: bool = False,
    token_hint: None | str = None,
) -> Credentials:
    """Resolve `(username, token)` for @service reachable at @url.

    Tries the non-interactive sources (environment variables @env_vars, ~/.netrc, keyring)
    and falls back to a terminal prompt. When @store is set (or the user opts in interactively)
    freshly entered credentials are written to the keyring. For TUI applications use
    `aresolve_credentials`, which obtains missing credentials via an injected prompt instead.
    """
    hostname = urlparse(url).netloc
    if (creds := lookup_credentials(hostname=hostname, env_vars=env_vars)) is not None:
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


async def aresolve_credentials(  # noqa: PLR0913 - keyword-only configuration arguments
    *,
    service: str,
    url: str,
    prompt: CredentialPrompt,
    env_vars: None | tuple[str, str] = None,
    store: bool = False,
    token_hint: None | str = None,
) -> Credentials:
    """Async counterpart to `resolve_credentials` for interactive UIs (e.g. a TUI).

    Tries the non-interactive sources (environment, ~/.netrc, keyring) and, if none match,
    awaits @prompt to obtain credentials (e.g. via a dialog), passing @store as the default
    for the prompt's "store in keyring" choice. Freshly entered credentials are stored in the
    keyring when the prompt requests it. Raises `CredentialsError` if @prompt yields nothing
    (e.g. the user cancelled).
    """
    hostname = urlparse(url).netloc
    if (creds := lookup_credentials(hostname=hostname, env_vars=env_vars)) is not None:
        return creds

    if (result := await prompt(service, token_hint or url, store)) is None:
        raise CredentialsError(f"No credentials provided for {service} at {url}")

    creds, store = result
    if store:
        store_credentials(service, hostname, *creds)

    return creds
