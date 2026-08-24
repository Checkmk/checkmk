#!/usr/bin/env python3

"""Provides access to a Jira instance with some convenience functionality

Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

from collections.abc import Iterable, Mapping

import asyncio
import re

from jira import JIRA, Issue
# from rich import print

from cwz.credentials import CredentialPrompt, aresolve_credentials, resolve_credentials


class JiraClient:
    def __init__(self, url: str, prompt: CredentialPrompt | None = None) -> None:
        self.url = url
        # an optional async prompt (e.g. a TUI dialog) for obtaining missing credentials
        self._prompt = prompt

    async def __aenter__(self) -> "JiraClient":
        token_hint = f"{self.url}/secure/ViewProfile.jspa"
        if self._prompt is not None:
            username, token = await aresolve_credentials(
                service="Jira", url=self.url, prompt=self._prompt, token_hint=token_hint
            )
        else:
            username, token = resolve_credentials(
                service="Jira", url=self.url, token_hint=token_hint
            )
        self._session = await asyncio.to_thread(
            JIRA,
            server=self.url,
            # basic_auth=(username, token),
            token_auth=token,
            validate=True,
            # timeout=1,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._session:
            self._session.close()

    def extract(self, issue: Issue) -> Mapping[str, object]:
        fields = issue.raw["fields"]

        sprints = [
            dict(
                (key, None if val == "<null>" else val)
                for raw_attrs in (re.match(r"^com.*\[(.*)\]$", raw_sprint, re.DOTALL).group(1),)
                for part in re.split(r",(?=[A-Za-z_]\w*=)", raw_attrs)
                for key, _, val in (part.partition("="),)
            )
            for raw_sprint in (fields["customfield_10104"] or [])
        ]

        return {
            "id": issue.raw["id"],
            "key": issue.raw["key"],
            "summary": fields["summary"],
            # "description": fields['description'],
            "creator": (fields.get("creator") or {"displayName": "None"})["displayName"],
            "reporter": (fields.get("reporter") or {"displayName": "None"})["displayName"],
            "assignee": (fields.get("assignee") or {"displayName": "None"})["displayName"],
            "created": fields["created"],
            "status": fields["status"]["name"],
            # "versions": [v['name'] for v in fields['versions']],
            # "fixVersions": [v['name'] for v in fields['fixVersions']],
            # "components": [c['name'] for c in fields['components']],
            "issuetype": fields["issuetype"]["name"],
            "sprints": sprints,
        }

    async def fetch_issues(self, query: str | None = None) -> Iterable[Mapping[str, object]]:
        issues = []

        FIELDS = [
            # key
            # id
            # 'comment',
            "summary",
            # 'description',
            "issuetype",
            "created",
            "status",
            "creator",
            # 'versions',
            "reporter",
            "assignee",
            "component_owner",
            # 'fixVersions',
            # 'components',
            "customfield_10104",
        ]
        FIELDS = ["*all"]
        while True:
            chunk = await asyncio.to_thread(
                self._session.search_issues,
                jql_str=query,
                startAt=len(issues),
                maxResults=100,
                fields=",".join(FIELDS),
            )
            if not (issues_chunk := [self.extract(issue) for issue in chunk]):
                break
            issues.extend(issues_chunk)

        return issues

    async def components(self, query: str | None = None) -> Iterable[Mapping[str, object]]:
        projects = self._session.projects()

        for project in projects:
            print(f"# {project}")
            for component in sorted(
                self._session.project_components(project), key=lambda c: c.name
            ):
                print(f"  - {component.name}")


async def demo_list_issues() -> None:
    async with JiraClient("https://jira.lan.tribe29.com") as jira_session:
        issues = await jira_session.fetch_issues("status!=closed and assignee=currentUser()")
        for i in issues:
            print(
                # f"{i['key']:10} "
                f"[link=https://jira.lan.tribe29.com/browse/{i['key']:10}]"
                f"{i['key']:10}"
                f" {i['summary']:100}"
                "[/link] ("
                f"{str(i['reporter']):22}, "
                f"{i['status']:24}, "
                f"{[s['name'] for s in i['sprints']]}, "
                ")"
                # f"a={str(i['assignee']):22}"
                # f"f={str(i['fixVersions'] and i['fixVersions'][0]):10}"
            )
    #     print(max(len(str(i['status'])) for i in issues))
    print(len(issues))


async def demo_list_components() -> None:
    async with JiraClient("https://jira.lan.tribe29.com") as jira_session:
        await jira_session.components()


if __name__ == "__main__":
    # asyncio.run(demo_list_issues())
    asyncio.run(demo_list_components())
