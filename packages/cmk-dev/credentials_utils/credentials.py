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
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlparse

import secretstorage

Credentials = tuple[str, str]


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
        collection.create_item(
            label=f"{service} ({hostname})",
            attributes={"server": hostname, "username": username},
            secret=password.encode(),
            replace=True,
        )


def resolve_credentials(
    *,
    service: str,
    url: str,
    env_vars: None | tuple[str, str] = None,
    store: bool = False,
    token_hint: None | str = None,
) -> Credentials:
    """Resolve `(username, token)` for @service reachable at @url.

    Tries in order: environment variables (@env_vars=(username_var, token_var)), ~/.netrc,
    the secret-service keyring and finally an interactive prompt. When @store is set (or the
    user opts in interactively) the freshly entered credentials are written to the keyring.
    """
    hostname = urlparse(url).netloc
    if (creds := credentials_from_env(env_vars)) is not None:
        log().debug("using credentials from environment for %s", hostname)
    elif (creds := credentials_from_netrc(hostname)) is not None:
        log().debug("using credentials from .netrc for %s", hostname)
    elif (creds := credentials_from_keyring(hostname)) is not None:
        log().debug("using credentials from keyring for %s", hostname)
        store = False
    else:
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
