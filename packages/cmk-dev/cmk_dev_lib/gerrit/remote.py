#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Where a Gerrit instance is and how to ask it over ssh

`GerritRemote` is the connection a checkout's `origin` remote (or a config) names;
`ssh_query` runs `gerrit query` over ssh without blocking the event loop and returns
its rows as `QueryChange` models.
"""

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cmk_dev_lib.gerrit.client import GerritBase
from pydantic import ConfigDict, Field, ValidationError

# what a query returns per change unless the caller asks for less
DEFAULT_QUERY_OPTIONS = (
    "--current-patch-set",
    "--files",
    "--commit-message",
    "--all-reviewers",
    "--dependencies",
    "--comments",
)
_QUERY_TIMEOUT = 40.0  # seconds; a slow ssh minute happens, a hung connection must not
_SSH_REMOTE = re.compile(r"ssh://(?:([^@/]+)@)?([^:/]+):(\d+)/(.+?)(?:\.git)?/?$")


def _log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("cmk_dev_lib.gerrit.remote")


class GerritQueryError(RuntimeError):
    """Raised when `gerrit query` over ssh fails (network, auth, timeout)."""


@dataclass(frozen=True)
class GerritRemote:
    """A Gerrit instance plus project, as a checkout's ssh remote names it. @https_url is
    the web / REST base; it defaults to `https://<host>`, a caller that knows better (a
    --gerrit-url with scheme, port or path) passes it.

    >>> GerritRemote("me", "review.example.com", 29418, "p").https_url
    'https://review.example.com'
    >>> GerritRemote("me", "gerrit", 29418, "p", "http://gerrit:8080/r").change_url(1)
    'http://gerrit:8080/r/c/p/+/1'
    """

    user: str
    host: str
    port: int
    project: str
    https_url: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        """Defaults the REST base to the host."""
        object.__setattr__(
            self, "https_url", (self.https_url or f"https://{self.host}").rstrip("/")
        )

    @classmethod
    def from_url(cls, url: str, default_user: str = "") -> GerritRemote | None:
        """Parses `ssh://[user@]host:port/project[.git]`; None for anything else.

        >>> GerritRemote.from_url("ssh://me@review.example.com:29418/check_mk")
        GerritRemote(user='me', host='review.example.com', port=29418, project='check_mk', \
https_url='https://review.example.com')
        >>> GerritRemote.from_url("https://github.com/x/y") is None
        True
        """
        if not (m := _SSH_REMOTE.match(url.strip())):
            return None
        return cls(user=m[1] or default_user, host=m[2], port=int(m[3]), project=m[4])

    @classmethod
    async def from_checkout(cls, repo: Path, default_user: str = "") -> GerritRemote | None:
        """The Gerrit remote `origin` of the git checkout @repo points to, or None."""
        try:
            process = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(repo),
                "remote",
                "get-url",
                "origin",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return None
        stdout, _ = await process.communicate()
        return cls.from_url(stdout.decode(errors="replace"), default_user)

    def change_url(self, number: int, project: str | None = None) -> str:
        """The web page of change @number of @project, by default this remote's.

        >>> GerritRemote("me", "review.example.com", 29418, "check_mk").change_url(42)
        'https://review.example.com/c/check_mk/+/42'
        >>> GerritRemote("me", "review.example.com", 29418, "check_mk").change_url(42, "x")
        'https://review.example.com/c/x/+/42'
        """
        return f"{self.https_url}/c/{project or self.project}/+/{number}"


class QueryRow(GerritBase):
    """A `gerrit query --format=JSON` object. It spells its keys in camelCase and its
    times in epoch seconds, unlike REST, so these are models of their own. Fields no
    model names are kept (extra="allow"): a caller asks for what it needs via options."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class QueryAccount(QueryRow):
    name: str | None = None
    email: str | None = None
    username: str | None = None


class QueryApproval(QueryRow):
    type: str
    value: int
    by: QueryAccount | None = None
    granted_on: int | None = Field(default=None, alias="grantedOn")


class QueryPatchSet(QueryRow):
    number: int
    revision: str
    approvals: list[QueryApproval] = Field(default_factory=list)
    created_on: int | None = Field(default=None, alias="createdOn")


class QueryChange(QueryRow):
    number: int
    project: str
    branch: str
    id: str  # the Change-Id
    subject: str
    status: str
    owner: QueryAccount
    url: str | None = None
    topic: str | None = None
    created_on: int | None = Field(default=None, alias="createdOn")
    last_updated: int | None = Field(default=None, alias="lastUpdated")
    current_patch_set: QueryPatchSet | None = Field(default=None, alias="currentPatchSet")


async def ssh_query(
    remote: GerritRemote,
    query: str,
    *,
    options: Sequence[str] = DEFAULT_QUERY_OPTIONS,
) -> Sequence[QueryChange]:
    """The changes `gerrit query @query` returns over ssh (the trailing stats row dropped).

    Raises GerritQueryError on any failure, including _QUERY_TIMEOUT passing, rather than
    returning [], which a caller could not tell apart from "no changes". A caller that
    wants less waiting wraps it in `asyncio.timeout()`; cancelled, the ssh process is
    killed rather than left behind. stdin is /dev/null: ssh forwards its stdin to the
    remote command, and an inherited terminal would lose keystrokes to it.
    """
    process = await asyncio.create_subprocess_exec(
        "ssh",
        "-o",
        "ConnectTimeout=8",
        "-p",
        str(remote.port),
        f"{remote.user}@{remote.host}" if remote.user else remote.host,
        "gerrit",
        "query",
        "--format=JSON",
        *options,
        query,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(_QUERY_TIMEOUT):
            stdout, stderr = await process.communicate()
    except TimeoutError:
        raise GerritQueryError(f"gerrit query timed out after {_QUERY_TIMEOUT:g}s") from None
    finally:
        if process.returncode is None:  # timed out or cancelled
            process.kill()
            await process.wait()
    if process.returncode != 0:
        last = (stderr.decode(errors="replace").strip().splitlines() or [""])[-1][:160]
        raise GerritQueryError(
            f"gerrit query failed ({process.returncode})" + (f": {last}" if last else "")
        )
    changes = []
    for line in stdout.decode(errors="replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            # astrein: disable=logging-named-placeholder
            _log().debug("skipping non-JSON line %r", line[:80])
            continue
        if "number" not in obj:  # the stats row
            continue
        try:
            changes.append(QueryChange.model_validate(obj))
        except ValidationError as exc:
            raise GerritQueryError(f"gerrit query returned an unexpected row: {exc}") from exc
    return changes
