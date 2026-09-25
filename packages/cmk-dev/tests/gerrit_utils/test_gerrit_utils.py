#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for cwz.gerrit_utils - a fake ssh and a local HTTP server, no real Gerrit."""

import asyncio
import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from cwz.gerrit_utils.client import (
    CodeOwner,
    CodeOwnersClient,
    GerritClient,
    GerritCommitPerson,
    gerrit_time,
)
from cwz.gerrit_utils.remote import GerritQueryError, GerritRemote, ssh_query

REMOTE = GerritRemote(user="me", host="review.example.com", port=29418, project="check_mk")
SEPT_25_11_52_04_UTC = 1790337124
KILLED_WITHIN_S = 10


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True)  # noqa: S603, S607 - test fixture setup


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("ssh://me@review.example.com:29418/check_mk", REMOTE),
        ("ssh://review.example.com:29418/check_mk.git\n", REMOTE),  # user from default
        ("https://github.com/checkmk/checkmk", None),
        ("", None),
    ],
)
def test_remote_from_url(url: str, expected: None | GerritRemote) -> None:
    """ssh remotes with and without user and .git parse; anything else is None."""
    assert GerritRemote.from_url(url, default_user="me") == expected


def test_remote_from_checkout(tmp_path: Path) -> None:
    """A checkout's origin names the connection; no checkout, no remote."""
    _git("init", "-q", str(tmp_path))
    _git(
        "-C", str(tmp_path), "remote", "add", "origin", "ssh://me@review.example.com:29418/check_mk"
    )
    assert asyncio.run(GerritRemote.from_checkout(tmp_path)) == REMOTE
    assert asyncio.run(GerritRemote.from_checkout(tmp_path / "missing")) is None


def test_change_url_and_rest_timestamps() -> None:
    """Web links and REST timestamps as the rest of cwz sees them; garbage raises."""
    assert REMOTE.change_url(42) == "https://review.example.com/c/check_mk/+/42"
    assert gerrit_time("2026-09-25 11:52:04.000000000").timestamp() == SEPT_25_11_52_04_UTC
    person = {"name": "n", "email": "e", "time": "2026-09-25 11:52:04.000000000"}
    assert GerritCommitPerson.model_validate(person).time.timestamp() == SEPT_25_11_52_04_UTC
    with pytest.raises(ValueError, match="not a date"):
        gerrit_time("not a date")


def test_a_rest_url_with_scheme_port_and_path_is_kept() -> None:
    """https_url is a field: only when nobody names one it is derived from the host."""
    remote = GerritRemote("me", "gerrit", 29418, "p", "http://gerrit:8080/r/")
    assert remote.https_url == "http://gerrit:8080/r"
    assert remote == GerritRemote("me", "gerrit", 29418, "p")


def _row(number: int, subject: str) -> Mapping[str, Any]:
    """A `gerrit query` row as the server spells it."""
    return {
        "number": number,
        "project": "check_mk",
        "branch": "master",
        "id": f"I{number:040}",
        "subject": subject,
        "status": "NEW",
        "owner": {"name": "Me", "username": "me"},
        "lastUpdated": 1790337124,
        "commitMessage": "m",
        "currentPatchSet": {
            "number": 1,
            "revision": "c0ffee",
            "approvals": [{"type": "Verified", "value": "-1", "by": {"username": "ci"}}],
        },
    }


def _fake_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """Puts an `ssh` running @script first on PATH."""
    ssh = tmp_path / "ssh"
    ssh.write_text(f"#!/bin/sh\n{script}\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")


def test_ssh_query_returns_the_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One JSON object per change; the stats row and noise are dropped."""
    rows = [_row(1, "a"), _row(2, "b"), {"type": "stats"}]
    _fake_ssh(
        tmp_path, monkeypatch, "echo 'noise'\n" + "\n".join(f"echo '{json.dumps(r)}'" for r in rows)
    )
    changes = asyncio.run(ssh_query(REMOTE, "status:open"))
    assert [(c.number, c.subject) for c in changes] == [(1, "a"), (2, "b")]
    patch_set = changes[0].current_patch_set
    assert patch_set is not None
    assert [(a.type, a.value) for a in patch_set.approvals] == [("Verified", -1)]
    assert changes[0].model_dump(by_alias=True, exclude_unset=True)["commitMessage"] == "m"


def test_ssh_query_rejects_rows_it_does_not_understand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row without the basics is an error, not a change with holes."""
    _fake_ssh(tmp_path, monkeypatch, "echo '{\"number\": 1}'")
    with pytest.raises(GerritQueryError, match="unexpected row"):
        asyncio.run(ssh_query(REMOTE, "status:open"))


def test_ssh_query_raises_instead_of_returning_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed query must not look like an empty result."""
    _fake_ssh(tmp_path, monkeypatch, "echo 'Permission denied (publickey).' >&2\nexit 255")
    with pytest.raises(GerritQueryError, match=r"255.*Permission denied"):
        asyncio.run(ssh_query(REMOTE, "status:open"))


def test_ssh_query_is_killed_when_the_caller_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling (here by a timeout) does not wait for, or leave behind, the ssh process."""
    pid_file = tmp_path / "pid"
    _fake_ssh(tmp_path, monkeypatch, f"echo $$ > {pid_file}\nexec sleep 30")

    async def give_up() -> None:
        async with asyncio.timeout(1):
            await ssh_query(REMOTE, "status:open")

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(give_up())
    assert time.monotonic() - started < KILLED_WITHIN_S
    pid = pid_file.read_text().strip()
    assert not Path(f"/proc/{pid}").exists()


def test_client_put_delete_and_post_with_a_body() -> None:
    """The write verbs send JSON and strip the XSSI prefix like get() does."""
    seen: list[tuple[str, str, Any]] = []

    async def handle(request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else None
        seen.append((request.method, request.path, body))
        if request.method == "DELETE":
            return web.Response(status=204)
        return web.Response(text=")]}'\n" + json.dumps({"ok": request.method}))

    async def scenario() -> list[Mapping[str, str]]:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        async with TestServer(app) as server:
            url = str(server.make_url("/"))
            async with GerritClient(url, "me", "token") as client:
                return [
                    await client.put("a/changes/1/topic", {"topic": "t"}),
                    await client.post("a/changes/1/review", body={"message": "hi"}),
                    await client.delete("a/changes/1/hashtags") or {},
                ]

    answers = asyncio.run(scenario())
    assert answers == [{"ok": "PUT"}, {"ok": "POST"}, {}]
    assert seen == [
        ("PUT", "/a/changes/1/topic", {"topic": "t"}),
        ("POST", "/a/changes/1/review", {"message": "hi"}),
        ("DELETE", "/a/changes/1/hashtags", None),
    ]


def test_code_owners_of_a_branch_or_a_change_in_one_request_each() -> None:
    """Branch or change scope, DETAILS inline: one request per path, no account lookups."""
    queries: list[tuple[str, str | None]] = []

    async def handle(request: web.Request) -> web.Response:
        queries.append((request.raw_path.split("?")[0], request.query.get("o")))
        owner = {"account": {"_account_id": 3, "name": "Owner", "email": "o@example.com"}}
        return web.Response(text=")]}'\n" + json.dumps({"code_owners": [owner]}))

    async def scenario() -> list[Sequence[CodeOwner]]:
        app = web.Application()
        app.router.add_route("GET", "/{tail:.*}", handle)
        async with (
            TestServer(app) as server,
            GerritClient(str(server.make_url("/")), "me", "token") as client,
        ):
            owners = CodeOwnersClient(client, "check_mk", "master")
            return [
                await owners.owners_for("a/x.py"),
                await owners.owners_for("a/x.py", change=7, revision="2"),
            ]

    on_branch, in_change = asyncio.run(scenario())
    assert [o.email for o in on_branch] == [o.email for o in in_change] == ["o@example.com"]
    assert in_change[0].account.name == "Owner"
    assert queries == [
        ("/a/projects/check_mk/branches/master/code_owners/a%2Fx.py", "DETAILS"),
        ("/a/changes/7/revisions/2/code_owners/a%2Fx.py", "DETAILS"),
    ]


def test_params_repeat_keys_and_are_encoded() -> None:
    """Pairs repeat q=, values are URL-encoded, None is dropped, a bare POST gets no "?",
    and a Gerrit below a path keeps it."""
    seen: list[str] = []

    async def handle(request: web.Request) -> web.Response:
        seen.append(request.raw_path)
        return web.Response(text=")]}'\n[]")

    async def scenario() -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        async with (
            TestServer(app) as server,
            GerritClient(str(server.make_url("/r")), "me", "token") as client,
        ):
            await client.get("a/changes/", [("q", "owner:self is:open"), ("q", "has:draft")])
            await client.get("a/accounts/self", {"o": None})
            await client.post("a/changes/1/submit")

    asyncio.run(scenario())
    assert seen == [
        "/r/a/changes/?q=owner:self+is:open&q=has:draft",
        "/r/a/accounts/self",
        "/r/a/changes/1/submit",
    ]


def test_ssh_query_does_not_hand_ssh_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ssh forwards its stdin to the remote command: an inherited tty would lose keys to it.
    With stdin on /dev/null a reading ssh sees EOF at once instead of waiting."""
    _fake_ssh(tmp_path, monkeypatch, f"cat\necho '{json.dumps(_row(1, 'a'))}'")

    async def bounded() -> int:
        async with asyncio.timeout(5):
            return len(await ssh_query(REMOTE, "change:1"))

    assert asyncio.run(bounded()) == 1


def test_trace_configs_see_every_request() -> None:
    """A caller's request log hears about each request, including library-made ones."""
    heard: list[tuple[str, int]] = []

    async def on_end(_session: object, _ctx: object, params: aiohttp.TraceRequestEndParams) -> None:
        heard.append((params.method, params.response.status))

    trace = aiohttp.TraceConfig()
    trace.on_request_end.append(on_end)

    async def handle(_request: web.Request) -> web.Response:
        return web.Response(text=")]}'\n" + json.dumps({"code_owners": []}))

    async def scenario() -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        async with (
            TestServer(app) as server,
            GerritClient(str(server.make_url("/")), "me", "token", trace_configs=[trace]) as client,
        ):
            await client.get("a/accounts/self")
            for path in ("a", "b"):
                await client.code_owners(path, project="p", branch="master", change=1)

    asyncio.run(scenario())
    assert heard == [("GET", 200)] * 3
