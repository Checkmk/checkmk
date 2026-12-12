#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="explicit-override"

"""Tests for cmk_dev_lib.jira against a local fake Jira REST API - no real Jira."""

import asyncio
import json
import threading
from collections.abc import Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

import pytest
from cmk_dev_lib.jira import client as jira_client
from cmk_dev_lib.jira.client import (
    alookup_token,
    IssueStatus,
    JiraClient,
    select_token,
    store_token,
)

NEW_FIELDS = (
    "assignee_name",
    "updated",
    "priority",
    "components",
    "last_commenter_name",
    "last_comment",
)
TRANSITIONS = [
    {"id": "11", "name": "Start", "to": {"name": "In Progress"}, "fields": {}},
    {"id": "41", "name": "Close", "to": {"name": "Closed"}, "fields": {"resolution": {}}},
]


class FakeJira(BaseHTTPRequestHandler):
    """The few Jira REST endpoints the client uses; records what it was sent."""

    calls: ClassVar[list[tuple[str, str, Any]]] = []

    # astrein: disable=http-status-literal
    def _answer(self, body: object, status: int = 200) -> None:
        data = b"" if status == HTTPStatus.NO_CONTENT else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """Issue fields and transitions."""
        self.calls.append(("GET", self.path, self.headers.get("Authorization")))
        if "/transitions" in self.path:
            self._answer({"transitions": TRANSITIONS})
        elif self.path.endswith("/myself"):
            self._answer({"name": "frans.fuerst", "displayName": "Frans"})
        elif "/search" in self.path:
            issue = {
                "id": "1",
                "key": "CMK-1",
                "fields": {
                    "summary": "Fix it",
                    "created": "2026-09-25",
                    "updated": "2026-09-26",
                    "status": {"name": "Open"},
                    "issuetype": {"name": "Bug"},
                    "assignee": {"name": "frans.fuerst", "displayName": "Frans"},
                    "priority": {"name": "Major"},
                    "components": [{"name": "BI"}, {"name": "Agent Bakery"}],
                    "comment": {
                        "comments": [
                            {"author": {"name": "frans.fuerst"}},
                            {
                                "author": {"name": "someone.else", "displayName": "Some One"},
                                "body": "first\nsecond",
                                "created": "2026-09-26T10:00:00.000+0000",
                                "id": "42",
                            },
                        ]
                    },
                },
            }
            self._answer({"issues": [] if "startAt=0" not in self.path else [issue]})
        else:
            fields = {
                "status": {"name": "In Review"},
                "summary": "Fix it",
                "reporter": {"name": "rep.orter", "key": "old-key"},
            }
            self._answer({"id": "1", "key": "CMK-1", "self": "x", "fields": fields})

    def do_POST(self) -> None:
        """Transitions and comments."""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append(("POST", self.path, body))
        self._answer(
            {"id": "c1", "body": body.get("body", "")}, 201 if "comment" in self.path else 204
        )

    def log_message(self, *_args: object) -> None:
        """Quiet."""


@pytest.fixture(name="jira_url")
def fixture_jira_url() -> Iterator[str]:
    """A fake Jira on a free local port."""
    FakeJira.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeJira)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_status_transition_by_target_and_comment(jira_url: str) -> None:
    """One GET for the status; a move is found by its target and carries the comment."""

    async def scenario() -> IssueStatus:
        async with JiraClient(jira_url, "pat") as jira:
            status = await jira.status("CMK-1")
            await jira.transition_to("CMK-1", "closed", comment="done", resolution="Fixed")
            await jira.transition_to("CMK-1", "In Progress", resolution="Fixed")
            await jira.add_comment("CMK-1", "hello")
            with pytest.raises(LookupError):
                await jira.transition_to("CMK-1", "Nowhere")
            return status

    assert asyncio.run(scenario()) == IssueStatus("In Review", "Fix it", "rep.orter")
    assert FakeJira.calls[0][2] == "Bearer pat"
    posts = [(path, body) for method, path, body in FakeJira.calls if method == "POST"]
    assert posts == [
        (
            "/rest/api/2/issue/CMK-1/transitions",
            {
                "transition": {"id": "41"},
                "fields": {"resolution": {"name": "Fixed"}},
                "update": {"comment": [{"add": {"body": "done"}}]},
            },
        ),
        # no resolution field on this transition, so none is sent
        ("/rest/api/2/issue/CMK-1/transitions", {"transition": {"id": "11"}, "fields": {}}),
        ("/rest/api/2/issue/CMK-1/comment", {"body": "hello"}),
    ]


def test_the_token_comes_from_a_variable_without_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """$JIRA_PAT is enough for select_token and alookup_token; nothing asks for a username."""
    monkeypatch.setenv("JIRA_PAT", "from-env")
    assert select_token("https://jira.example.com") == "from-env"
    assert asyncio.run(alookup_token("https://jira.example.com")) == "from-env"


def test_issues_come_page_by_page(jira_url: str) -> None:
    """fetch_issues pages through search until a page is empty."""

    async def scenario() -> list[Any]:
        async with JiraClient(jira_url, "pat") as jira:
            return list(await jira.fetch_issues("assignee=currentUser()"))

    [issue] = asyncio.run(scenario())
    assert issue["key"] == "CMK-1"
    assert {key: issue[key] for key in NEW_FIELDS} == {
        "assignee_name": "frans.fuerst",
        "updated": "2026-09-26",
        "priority": "Major",
        "components": ["BI", "Agent Bakery"],
        "last_commenter_name": "someone.else",
        "last_comment": {
            "author": "Some One",
            "body": "first\nsecond",
            "created": "2026-09-26T10:00:00.000+0000",
            "id": "42",
        },
    }
    searches = [path for method, path, _ in FakeJira.calls if "/search" in path]
    assert [("startAt=0" in p, "startAt=1" in p) for p in searches] == [
        (True, False),
        (False, True),
    ]


def test_keys_come_page_by_page_without_fields(jira_url: str) -> None:
    """fetch_keys pages like fetch_issues but asks for the keys only."""

    async def scenario() -> set[str]:
        async with JiraClient(jira_url, "pat") as jira:
            return await jira.fetch_keys("component = BI")

    assert asyncio.run(scenario()) == {"CMK-1"}
    searches = [path for method, path, _ in FakeJira.calls if "/search" in path]
    assert [("startAt=0" in p, "startAt=1" in p, "fields=key" in p) for p in searches] == [
        (True, False, True),
        (False, True, True),
    ]


def test_myself_is_the_token_s_user(jira_url: str) -> None:
    """myself() is Jira's answer to who the token belongs to."""

    async def scenario() -> str:
        async with JiraClient(jira_url, "pat") as jira:
            return str((await jira.myself())["name"])

    assert asyncio.run(scenario()) == "frans.fuerst"


def test_a_stored_token_is_found_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """store_token writes what the lookups read: the keyring entry of the Jira host."""
    stored: list[tuple[str, ...]] = []
    monkeypatch.delenv("JIRA_PAT", raising=False)
    monkeypatch.setattr(jira_client, "store_credentials", lambda *a: stored.append(a))
    store_token("https://jira.example.com", "pat")
    assert stored == [("Jira", "jira.example.com", "", "pat")]
