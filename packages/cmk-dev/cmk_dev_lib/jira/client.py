#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"

"""Provides access to a Jira instance with some convenience functionality"""

import asyncio
import re
from collections.abc import Mapping, Sequence
from typing import Any, cast, NamedTuple
from urllib.parse import quote, urlparse

import aiohttp
from cmk_dev_lib.credentials.credentials import (
    alookup_credentials,
    aresolve_credentials,
    CredentialPrompt,
    resolve_credentials,
    store_credentials,
)

# a personal access token has no user, so it comes from one variable
_JIRA_ENV_VARS = (None, "JIRA_PAT")
_REQUEST_TIMEOUT = 15  # seconds
_DOWNLOAD_TIMEOUT = 300  # seconds


def token_hint(url: str) -> str:
    """Where a user creates a personal access token on the Jira at @url."""
    return (
        f"{url}/secure/ViewProfile.jspa"
        "?selectedTab=com.atlassian.pats.pats-plugin:jira-user-personal-access-tokens"
    )


def select_token(url: str, *, token_command: str | None = None, store: bool = False) -> str:
    """The token for the Jira at @url: $JIRA_PAT, @token_command, ~/.netrc, the keyring, else
    a terminal prompt (stored in the keyring with @store) - see `resolve_credentials`."""
    return resolve_credentials(
        service="Jira",
        url=url,
        env_vars=_JIRA_ENV_VARS,
        token_command=token_command,
        store=store,
        token_hint=token_hint(url),
    )[1]


async def aselect_token(
    url: str, prompt: CredentialPrompt, *, token_command: str | None = None, store: bool = False
) -> str:
    """Like `select_token`, but asks via the async @prompt (e.g. a TUI dialog)."""
    _username, token = await aresolve_credentials(
        service="Jira",
        url=url,
        prompt=prompt,
        env_vars=_JIRA_ENV_VARS,
        token_command=token_command,
        store=store,
        token_hint=token_hint(url),
    )
    return token


async def alookup_token(url: str, *, token_command: str | None = None) -> str | None:
    """The token from the same sources as `select_token`, without asking; None if none has
    one."""
    creds = await alookup_credentials(
        hostname=urlparse(url).netloc,
        env_vars=_JIRA_ENV_VARS,
        token_command=token_command,
    )
    return None if creds is None else creds[1]


def store_token(url: str, token: str) -> None:
    """Keeps @token for the Jira at @url in the keyring, where the lookups find it (a PAT
    has no user). Raises CredentialsError without a keyring."""
    store_credentials("Jira", urlparse(url).netloc, "", token)


class IssueStatus(NamedTuple):
    status: str
    summary: str
    reporter: str  # the Jira Server username a `[~name]` mention wants


class JiraClient:
    """Jira's REST API (v2) on one aiohttp session, authenticated with a personal access
    token (see `select_token` / `aselect_token` for finding one)."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        trace_configs: Sequence[aiohttp.TraceConfig] | None = None,
    ) -> None:
        """@trace_configs see every request the session makes (e.g. a caller's request log)."""
        self.url = url.rstrip("/")
        self._token = token
        self._trace_configs = list(trace_configs or ())
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> JiraClient:
        """Opens the session"""
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
            trace_configs=self._trace_configs,
        )
        return self

    async def __aexit__(self, *args: object) -> None:
        """Closes the session"""
        if self._session:
            await self._session.close()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        assert self._session
        async with self._session.request(
            method, f"{self.url}/rest/api/2/{path}", params=params, json=body, raise_for_status=True
        ) as response:
            return await response.json(content_type=None)  # None for an empty body

    @staticmethod
    def extract(issue: Mapping[str, Any]) -> Mapping[str, object]:
        fields = issue["fields"]

        def sprint(raw_sprint: str) -> Mapping[str, str | None]:
            raw_attrs = (
                match[1] if (match := re.match(r"^com.*\[(.*)\]$", raw_sprint, re.DOTALL)) else ""
            )
            return {
                key: None if val == "<null>" else val
                for part in re.split(r",(?=[A-Za-z_]\w*=)", raw_attrs)
                for key, _, val in (part.partition("="),)
            }

        return {
            "id": issue["id"],
            "key": issue["key"],
            "summary": fields["summary"],
            "creator": (fields.get("creator") or {"displayName": "None"})["displayName"],
            "reporter": (fields.get("reporter") or {"displayName": "None"})["displayName"],
            "assignee": (fields.get("assignee") or {"displayName": "None"})["displayName"],
            "assignee_name": (fields.get("assignee") or {}).get("name"),
            "created": fields["created"],
            "updated": fields["updated"],
            "priority": (fields.get("priority") or {}).get("name"),
            "components": [component["name"] for component in fields.get("components") or []],
            "last_commenter_name": next(
                (
                    (comment.get("author") or {}).get("name")
                    for comment in reversed((fields.get("comment") or {}).get("comments") or [])
                ),
                None,
            ),
            "last_comment": next(
                (
                    {
                        "author": (comment.get("author") or {}).get("displayName") or "?",
                        "body": str(comment.get("body") or ""),
                        "created": str(comment.get("created") or ""),
                        "id": str(comment.get("id") or ""),
                    }
                    for comment in reversed((fields.get("comment") or {}).get("comments") or [])
                ),
                None,
            ),
            "status": fields["status"]["name"],
            "issuetype": fields["issuetype"]["name"],
            "sprints": [sprint(raw) for raw in fields.get("customfield_10104") or []],
        }

    async def fetch_issues(self, query: str | None = None) -> Sequence[Mapping[str, object]]:
        issues: list[Mapping[str, object]] = []
        while True:
            chunk = await self._request(
                "GET",
                "search",
                params={
                    "jql": query or "",
                    "startAt": len(issues),
                    "maxResults": 100,
                    "fields": "*all",
                },
            )
            if not (issues_chunk := [self.extract(issue) for issue in chunk["issues"]]):
                break
            issues.extend(issues_chunk)
        return issues

    async def fetch_keys(self, query: str) -> set[str]:
        """The keys of the issues matching @query, without their fields"""
        keys: set[str] = set()
        while True:
            chunk = await self._request(
                "GET",
                "search",
                params={"jql": query, "startAt": len(keys), "maxResults": 100, "fields": "key"},
            )
            if not chunk["issues"]:
                return keys
            keys.update(issue["key"] for issue in chunk["issues"])

    async def myself(self) -> Mapping[str, Any]:
        """The authenticated user (`name`, `displayName`, ...)"""
        return cast("Mapping[str, Any]", await self._request("GET", "myself"))

    async def status(self, key: str) -> IssueStatus:
        """Status name, summary and reporter of ticket @key, in one request."""
        issue = await self._request(
            "GET", f"issue/{quote(key)}", params={"fields": "status,summary,reporter"}
        )
        fields = issue.get("fields") or {}
        reporter = fields.get("reporter") or {}
        return IssueStatus(
            status=str((fields.get("status") or {}).get("name", "")),
            summary=str(fields.get("summary", "")),
            reporter=str(reporter.get("name") or reporter.get("key") or ""),
        )

    async def transitions(self, key: str) -> Sequence[Mapping[str, Any]]:
        """The transitions ticket @key offers from its current status, with their fields."""
        answer = await self._request(
            "GET", f"issue/{quote(key)}/transitions", params={"expand": "transitions.fields"}
        )
        return cast("Sequence[Mapping[str, Any]]", answer.get("transitions", []))

    async def transition_to(
        self, key: str, status: str, *, comment: str = "", resolution: str = ""
    ) -> None:
        """Moves ticket @key to @status, with @comment on the same transition (one request,
        no state where the comment landed but the move didn't).

        The transition is found by its target status, never by id: ids are local to a
        workflow and mean something else under another issue type. @resolution is only
        sent when the transition declares that field (a close does, a move to an
        acceptance status doesn't). Raises LookupError when no transition leads there."""
        want = status.casefold()
        transition = next(
            (
                t
                for t in await self.transitions(key)
                if str((t.get("to") or {}).get("name", "")).casefold() == want
            ),
            None,
        )
        if transition is None:
            raise LookupError(f"{key}: no transition to '{status}' from its current status")
        body: dict[str, Any] = {
            "transition": {"id": transition["id"]},
            "fields": (
                {"resolution": {"name": resolution}}
                if resolution and "resolution" in (transition.get("fields") or {})
                else {}
            ),
        }
        if comment:
            body["update"] = {"comment": [{"add": {"body": comment}}]}
        await self._request("POST", f"issue/{quote(key)}/transitions", body=body)

    async def issue(self, key: str) -> Mapping[str, Any]:
        """Ticket @key with all fields, their names and schemas (`expand=names,schema`)"""
        return cast(
            "Mapping[str, Any]",
            await self._request("GET", f"issue/{quote(key)}", params={"expand": "names,schema"}),
        )

    async def download(self, url: str) -> bytes:
        """The content at @url (e.g. an attachment's `content`), with a longer timeout"""
        assert self._session
        async with self._session.get(
            url, raise_for_status=True, timeout=aiohttp.ClientTimeout(total=_DOWNLOAD_TIMEOUT)
        ) as response:
            return await response.read()

    async def add_comment(self, key: str, body: str) -> None:
        """Adds a comment to ticket @key."""
        await self._request("POST", f"issue/{quote(key)}/comment", body={"body": body})

    async def components(self) -> Mapping[str, Sequence[str]]:
        """Component names per project key."""
        return {
            project["key"]: sorted(
                c["name"]
                for c in await self._request("GET", f"project/{quote(project['key'])}/components")
            )
            for project in await self._request("GET", "project")
        }


# astrein: disable=unused-private-name
async def _demo_list_issues() -> None:
    """Prints my open tickets"""
    url = "https://jira.lan.tribe29.com"
    async with JiraClient(url, select_token(url)) as jira_session:
        issues = await jira_session.fetch_issues("status!=closed and assignee=currentUser()")
        for i in issues:
            sprints = cast("Sequence[Mapping[str, str]]", i["sprints"])
            print(
                f"[link={url}/browse/{i['key']!s:10}]{i['key']!s:10} {i['summary']!s:100}[/link]"
                f" ({i['reporter']!s:22}, {i['status']!s:24}, {[s['name'] for s in sprints]})"
            )
    print(len(issues))


async def _demo_list_components() -> None:
    """Prints every project's components"""
    url = "https://jira.lan.tribe29.com"
    async with JiraClient(url, select_token(url)) as jira_session:
        for project, names in (await jira_session.components()).items():
            print(f"# {project}")
            for name in names:
                print(f"  - {name}")


if __name__ == "__main__":
    asyncio.run(_demo_list_components())
