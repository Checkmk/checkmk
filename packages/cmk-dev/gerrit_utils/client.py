#!/usr/bin/env python3
"""Provides access to a Gerrit instance with some convenience functionality

Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

# ruff: noqa: D411 doc
# ruff: noqa: D417 doc

import asyncio
import base64
import inspect
import json
import logging
import re
import sys
import tomllib
from argparse import ArgumentParser
from argparse import Namespace as Args
from collections import defaultdict
from collections.abc import (
    AsyncIterable,
    Callable,
    Coroutine,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import suppress
from datetime import UTC, date, datetime
from functools import wraps
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Any, Literal, TypeVar, cast  # fixme(frans): remove cast
from urllib.parse import quote, urljoin, urlparse

# from aiohttp.http_exceptions import HttpBadRequest
import aiohttp
from aiohttp import ClientResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    Json,
    ValidationError,
    field_validator,
    model_validator,
)
from rich.status import Status

from cwz.credentials import (
    CredentialPrompt,
    aresolve_credentials,
    credentials_from_netrc,
    resolve_credentials,
)

ReturnT = TypeVar("ReturnT")
# query parameters: pairs repeat a key (q=a&q=b), a Mapping can't; None values are dropped
Params = Mapping[str, None | str | int] | Sequence[tuple[str, None | str | int]]
Revision = int | str  # a patchset number, a commit, or "current"

DEFAULT_GERRIT_URL = "https://review.lan.tribe29.com"
DEFAULT_BRANCH = "master"
DEFAULT_PROJECT_NAME = "check_mk"
USE_GERRIT_FALLBACK = False
DEFAULT_REPO_CACHE_DIR = Path("~/.cache/cwz/gerrit-repo-files").expanduser()


def log() -> logging.Logger:
    """Returns the logger instance to use here"""
    return logging.getLogger("trickkiste.gerrit")


class GerritBase(BaseModel):
    model_config = ConfigDict(extra="ignore")
    # model_config = ConfigDict(extra="forbid")


class GerritAccountAvatar(GerritBase):
    url: str
    height: int


class GerritAccount(GerritBase):
    account_id: int = Field(..., alias="_account_id")
    name: str
    username: str
    status: None | str = None
    avatars: list[GerritAccountAvatar] = Field(default_factory=list)  # no avatar plugin: none
    email: None | str = None
    display_name: None | str = None


class GerritReviewer(GerritAccount):
    approvals: None | dict[str, str] = None  #': {'Code-Review': ' 0', 'Verified': ' 0'},
    tags: None | list[Literal["SERVICE_USER"]] = None
    status: None | str = None  # "Developer"


class GerritUser(GerritBase):
    account_id: int = Field(..., alias="_account_id")


class GerritAttentionSet(GerritBase):
    account: GerritUser
    last_update: datetime
    reason: str
    reason_account: None | GerritUser = None


class GerritSubmitRecordLabel(GerritBase):
    label: str
    status: str
    applied_by: None | GerritUser = None


class GerritSubmitRecord(GerritBase):
    rule_name: None | str = None
    status: Literal["NOT_READY", "OK", "CLOSED"]
    labels: None | list[GerritSubmitRecordLabel] = None
    requirements: None | list[Mapping[str, str]] = None


class GerritRevision(GerritBase):
    number: int = Field(..., alias="_number")
    ref: str
    description: None | str = None
    conflicts: None | Mapping[str, bool | str] = None
    kind: Literal["REWORK", "TRIVIAL_REBASE", "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE"]
    created: datetime
    uploader: GerritUser
    fetch: Mapping[str, Mapping[str, str]]
    branch: str


class GerritChange(GerritBase):
    number: int = Field(..., alias="_number")
    change_id: str
    owner: GerritUser
    subject: str
    project: str
    branch: str
    current_revision: None | str = None
    revisions: None | Mapping[str, GerritRevision] = None

    full_branch: str
    status: Literal["NEW", "MERGED", "ABANDONED"]
    created: datetime
    updated: datetime
    submitted: None | datetime = None
    id: str  # unique id := <project>~<number>
    virtual_id_number: int  # same as number
    triplet_id: str
    hashtags: list[str]
    submit_type: None | Literal["REBASE_IF_NECESSARY", "MERGE_IF_NECESSARY"] = None
    insertions: int
    deletions: int
    total_comment_count: int
    unresolved_comment_count: int
    has_review_started: bool
    meta_rev_id: str
    current_revision_number: int
    requirements: list[Mapping[str, str]]
    submit_records: list[GerritSubmitRecord]
    removed_from_attention_set: None | dict[str, GerritAttentionSet] = None
    attention_set: None | dict[str, GerritAttentionSet] = None
    work_in_progress: None | bool = None
    submission_id: None | str = None
    submitter: None | GerritUser = None
    topic: None | str = None
    more_changes: None | bool = Field(default=None, alias="_more_changes")
    revert_of: None | int = None
    cherry_pick_of_patch_set: None | int = None
    cherry_pick_of_change: None | int = None
    is_private: None | bool = None


def gerrit_time(v: object) -> datetime:
    """A timestamp as Gerrit spells it; raises ValueError for anything else.

    REST answers in UTC with nanoseconds ("2026-09-25 11:52:04.000000000", timezone-aware
    result), gitiles in local git form ("Fri Sep 25 11:52:04 2026 +0200") or ISO without
    zone (both naive, as git_log compares them).

    >>> gerrit_time("1970-01-01 00:01:40.000000000").timestamp()
    100.0
    >>> gerrit_time("Fri Sep 25 11:52:04 2026 +0200")
    datetime.datetime(2026, 9, 25, 11, 52, 4)
    """
    text = str(v)
    with suppress(ValueError):
        return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    with suppress(ValueError):
        return datetime.strptime(text.rsplit(" ", 1)[0], "%a %b %d %H:%M:%S %Y")  # noqa: DTZ007
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")  # noqa: DTZ007


class GerritCommitPerson(GerritBase):
    name: str
    email: str
    time: datetime

    @field_validator("time", mode="before")
    @classmethod
    def parse_time(cls, v: object) -> datetime:
        return gerrit_time(v)


class GerritCommit(GerritBase):
    # model_config = ConfigDict(extra="forbid")
    commit: str
    message: str
    author: GerritCommitPerson
    committer: GerritCommitPerson
    affected_files: Sequence[str] = []
    tree: str
    tree_diff: None | Sequence[Mapping[str, int | str]] = None
    parents: list[str]


class CodeOwnerAccount(GerritBase):
    """An account as the code-owners plugin returns it with o=DETAILS."""

    account_id: int = Field(..., alias="_account_id")
    name: None | str = None
    email: None | str = None
    username: None | str = None


class CodeOwner(GerritBase):
    """One entry of a code-owners answer (CodeOwnerInfo)."""

    account: CodeOwnerAccount

    @property
    def email(self) -> None | str:
        return self.account.email


class Component(GerritBase):
    component_id: str
    display_name: None | str = None  # will be derived from component_id if not available
    previous_name: None | str = None
    type: Literal["Component", "System", "Process"]
    description: None | str = None
    has_support_component: bool = False
    members_required: int
    code_location: None | Sequence[str]
    external_code_location: None | Sequence[str]
    component_owner_email: str  # component owner as in Jira - is code owner, too
    code_owners_email: Sequence[str]
    product_managers: Sequence[str] = ()
    tier: int | None = None

    @staticmethod
    def component_id_from(display_name: str) -> str:
        """Returns an FS safe, lowercase variant of a display name"""
        return (
            display_name.lower()
            .replace(" - ", "_")
            .replace("/", "_")
            .replace(",", "_")
            .replace(" ", "_")
            .replace("-", "_")
            .replace("&", "_and_")
            .replace("__", "_")
            .replace("__", "_")
        )

    @property
    def name(self) -> str:
        """Returns the display name if given, otherwise derives it from the component_id"""
        return self.display_name or self.display_name_from(self.component_id)

    @staticmethod
    def display_name_from(component_id: str) -> str:
        """To be used only if display name not explicitly given"""
        return component_id.replace("_", " ").title().replace(" And ", " and ")

    @staticmethod
    def sanatized_description(raw_description: str) -> str:
        return "\n".join(
            line
            for raw_line in raw_description.splitlines()
            if (line := raw_line.rstrip()).strip() != "-"
        ).strip()

    def dump_rich(self) -> str:
        description = self.description and self.description.splitlines()[0].strip(" -")
        rich_description = f" / [italic]{description}[/]" if description else ""
        return (
            rf"[bold cyan]{self.name}[/] [gray]\[{self.component_id}][/]"
            f"{rich_description}"
        )

    @model_validator(mode="before")
    @classmethod
    def fix_component_model(cls, obj: Json[dict[str, Any]]) -> Json[dict[str, Any]]:
        if "description" in obj:
            obj["description"] = cls.sanatized_description(obj["description"])
        if "checkmk_component" in obj:
            obj["display_name"] = obj["checkmk_component"]
            del obj["checkmk_component"]
        if "support_component" in obj:
            obj["has_support_component"] = bool(obj["support_component"])
            del obj["support_component"]
        if "number_required" in obj:
            obj["members_required"] = obj["number_required"]
            del obj["number_required"]
        return obj


class GerritClient:
    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        *,
        trace_configs: None | Sequence[aiohttp.TraceConfig] = None,
    ) -> None:
        """Initializes a GerritClient with given credentials. @trace_configs see every
        request the session makes (e.g. a caller's request log)."""
        self.url = url
        self._base = url.rstrip("/") + "/"  # with the slash urljoin keeps a base path
        self._username = username
        self._auth = aiohttp.BasicAuth(self._username, password)
        self._trace_configs = list(trace_configs or ())
        self._session: None | aiohttp.ClientSession = None
        self._accounts: MutableMapping[int, GerritAccount] = {}
        self._cached_file_contents: MutableMapping[tuple[str, str, str], str] = {}

    async def __aenter__(self) -> "GerritClient":
        """Creates a Gerrit session context"""
        self._session = aiohttp.ClientSession(auth=self._auth, trace_configs=self._trace_configs)
        return self

    async def __aexit__(self, *args: object) -> None:
        """Closes a Gerrit session"""
        if self._session:
            await self._session.close()

    @property
    def username(self) -> str:
        return self._username

    async def commit_id(self, project: str, branch: str) -> str:
        """Returns branch tip commit id of provided @project and @branch"""
        return (
            await self.get(
                f"a/projects/{quote(project, safe='')}/branches/{quote(branch, safe='')}"
            )
        )["revision"]

    async def get_commit_details(self, project: str, commit_id: str) -> GerritCommit:
        return GerritCommit.model_validate(
            await self.get(
                f"a/plugins/gitiles/{quote(project, safe='')}/+/{commit_id}",
                params={"format": "JSON"},
            )
        )

    async def get_commit_text(self, project: str, commit_id: str) -> str:
        return await self.get(
            f"a/plugins/gitiles/{quote(project, safe='')}/+/{commit_id}",
            params={"format": "TEXT"},
        )

    async def get_log(
        self, file_path: str, since: datetime | date, project: str, branch: str
    ) -> Sequence[GerritCommit]:
        """Returns git log output for a path since a given date.

        Args:
            file_path: Path to the file in the repository
            since: Date from which to start the log
            project: Project name
            branch: Branch name

        Returns:
            Sequence of tuples containing (commit_id, date, author, message, list of files affected)

        """
        ref = branch if "refs/" in branch else f"refs/heads/{branch}"
        endpoint = f"a/plugins/gitiles/{quote(project, safe='')}/+log/{quote(ref, safe='')}"
        if file_path:
            endpoint += f"/{quote(file_path.lstrip('/'), safe='')}"

        results: list[GerritCommit] = []
        cursor: None | str = None
        since_dt = (
            datetime.combine(since, datetime.min.time()) if isinstance(since, date) else since
        )

        while True:
            log_response: dict[str, Any] = await self.get(
                endpoint, params={"format": "JSON", "s": cursor}
            )
            logs = [GerritCommit.model_validate(raw) for raw in log_response.get("log", [])]

            for commit in logs:
                commit_response: dict[str, Any] = await self.get(
                    f"a/projects/{quote(project, safe='')}/commits/{commit.commit}/files"
                )
                commit.affected_files = [p for p in commit_response if p != "/COMMIT_MSG"]

            done = False
            for commit in logs:
                if commit.committer.time < since_dt:
                    done = True
                    break
                results.append(commit)

            if done or not (cursor := log_response.get("next")):
                break

        return results

    async def repo_file_content(self, file_path: str, project: str, branch: str) -> str:
        """Get the content of a file from Gerrit.

        Args:
            file_path: Path to the file in the repository
            branch: Branch name

        Returns:
            File content as string
        """
        if (file_path, project, branch) not in self._cached_file_contents:
            endpoint = (
                f"a/projects/{quote(project, safe='')}"
                f"/branches/{quote(branch, safe='')}"
                f"/files/{quote(file_path.lstrip('/'), safe='')}/content"
            )
            try:
                raw_response = cast("str", await self.get(endpoint))
            except aiohttp.ClientResponseError as exc:
                if exc.status == 404:  # noqa: PLR2004 (magic value)
                    raise FileNotFoundError(
                        f"File not found in {project}@{branch}: {file_path}"
                    ) from exc
                raise
            response_bytes = base64.b64decode(raw_response)
            try:
                self._cached_file_contents[file_path, project, branch] = response_bytes.decode(
                    "utf-8"
                )
            except UnicodeDecodeError:
                self._cached_file_contents[file_path, project, branch] = response_bytes.decode(
                    "latin-1"
                )
        return self._cached_file_contents[file_path, project, branch]

    async def list_files(self, project: str, branch: str) -> Sequence[str]:
        """Returns list of files on given @project and @branch"""
        entries: list[dict[str, str]] = (
            await self.get(
                f"a/plugins/gitiles/{quote(project, safe='')}"
                f"/+/{quote(branch if 'refs/' in branch else f'refs/heads/{branch}', safe='')}/",
                params={"format": "JSON", "recursive": "1", "long": "1"},
            )
        ).get("entries", [])
        return [f"/{entry['name']}" for entry in entries if entry["type"] == "blob"]

    async def change_reviewers(self, change: GerritChange) -> Iterable[GerritReviewer]:
        raw_reviewers: Json[dict[str, Any]] = await self.get(f"a/changes/{change.number}/reviewers")
        return [GerritReviewer.model_validate(raw) for raw in raw_reviewers]

    async def get_change_sets(self, change_id: str) -> Sequence[GerritChange]:
        return [
            GerritChange.model_validate(raw)
            for raw in cast(
                "list[Mapping[str, str]]",
                await self.get(
                    "a/changes/",
                    params={"q": f"change:{change_id}", "o": "ALL_REVISIONS"},
                ),
            )
        ]

    async def fetch_changes(self, query: Mapping[str, str]) -> AsyncIterable[GerritChange]:
        start_index = 0
        while True:
            if not (
                changes := [
                    GerritChange.model_validate(raw)
                    for raw in cast(
                        "list[Mapping[str, str]]",
                        await self.get(
                            "a/changes/",
                            params={
                                "q": " ".join(f"{key}:{value}" for key, value in query.items()),
                                "start": f"{start_index}",
                            },
                        ),
                    )
                ]
            ):
                return
            for change in changes:
                yield change
                continue
            start_index += len(changes)

    async def current_account(self) -> GerritAccount:
        """Returns the account of the currently authenticated user"""
        return GerritAccount.model_validate(await self.get("a/accounts/self"))

    async def get_account(self, user_or_id: GerritUser | int) -> GerritAccount:
        account_id = user_or_id.account_id if isinstance(user_or_id, GerritUser) else user_or_id
        if account_id not in self._accounts:
            self._accounts[account_id] = GerritAccount.model_validate(
                await self.get(f"a/accounts/{account_id}")
            )
        return self._accounts[account_id]

    def _url(self, request: str) -> str:
        return urljoin(self._base, request)

    @staticmethod
    def _query_pairs(params: None | Params) -> Sequence[tuple[str, str]]:
        """@params as the (key, value) pairs aiohttp encodes, None values dropped: a
        sequence of pairs, unlike a Mapping, can repeat a key (several q=)."""
        pairs = params.items() if isinstance(params, Mapping) else params or ()
        return [(key, str(value)) for key, value in pairs if value is not None]

    async def get[T](self, request: str, params: None | Params = None) -> T:
        assert self._session
        # fixme(frans): check for Authentication required
        query = self._query_pairs(params)
        log().debug("GET %s %s", request, query)
        async with self._session.get(
            self._url(request), params=query, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def post[T](
        self,
        request: str,
        params: None | Params = None,
        body: None | Mapping[str, Any] = None,
    ) -> T:
        assert self._session
        # fixme(frans): check for Authentication required
        query = self._query_pairs(params)
        log().debug("POST %s %s", request, query)
        async with self._session.post(
            self._url(request), params=query, json=body or {}, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def put[T](self, request: str, body: None | Mapping[str, Any] = None) -> T:
        """PUT @body (JSON) to @request; Gerrit answers some PUTs with an empty body"""
        assert self._session
        log().debug("PUT %s", request)
        async with self._session.put(
            self._url(request), json=body, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def delete(self, request: str) -> None:
        """DELETE @request"""
        assert self._session
        log().debug("DELETE %s", request)
        async with self._session.delete(self._url(request), raise_for_status=True):
            pass

    # --- changes, comments, drafts, reviews: one call per REST endpoint, answering with
    # --- Gerrit's JSON as it comes (ChangeInfo, CommentInfo, ... - see the REST API
    # --- documentation), for tools that keep the rows as they are. fetch_changes() is the
    # --- same query as GerritChange models. A revision is always the keyword `revision`:
    # --- a patchset number, a commit or "current" (the default).
    async def query(
        self, query: str, *, options: Sequence[str] = (), limit: None | int = None
    ) -> Sequence[Mapping[str, Any]]:
        """The ChangeInfo rows of @query, with the ChangeInfo @options (o=): all of them
        (paging past the server's query limit), or the first @limit."""
        return (await self.query_each([query], options=options, limit=limit))[0]

    async def query_each(
        self, queries: Sequence[str], *, options: Sequence[str] = (), limit: None | int = None
    ) -> Sequence[Sequence[Mapping[str, Any]]]:
        """One ChangeInfo list per query of @queries, in one request (repeated q=). A list
        the server cut off (`_more_changes` on its last row) is completed with a request
        of its own per further page, so every list is whole (or @limit long)."""
        if not queries:
            return []
        answer = await self._change_page(queries, options, limit, start=0)
        pages = [list(rows) for rows in ([answer] if len(queries) == 1 else answer)]
        for query, rows in zip(queries, pages, strict=True):
            while rows and rows[-1].get("_more_changes") and (limit is None or len(rows) < limit):
                rows[-1] = {k: v for k, v in rows[-1].items() if k != "_more_changes"}
                more = limit - len(rows) if limit is not None else None
                rows.extend(await self._change_page([query], options, more, start=len(rows)))
        return pages

    async def _change_page(
        self, queries: Sequence[str], options: Sequence[str], limit: None | int, *, start: int
    ) -> Any:  # noqa: ANN401 - one list, or one per query
        params: list[tuple[str, None | str | int]] = [("q", q) for q in queries]
        params += [("o", o) for o in options] + [("n", limit), ("start", start or None)]
        return await self.get("a/changes/", params)

    async def project_access(self, project: str) -> Mapping[str, Any]:
        """@project's access rights (ProjectAccessInfo)."""
        return await self.get(f"a/projects/{quote(project, safe='')}/access")

    async def suggest_reviewers(
        self, number: int, text: str, *, limit: int = 10
    ) -> Sequence[Mapping[str, Any]]:
        """Accounts and groups matching @text that could review change @number."""
        return await self.get(f"a/changes/{number}/suggest_reviewers", [("q", text), ("n", limit)])

    async def accounts(
        self, query: str, *, limit: int = 10, options: Sequence[str] = ()
    ) -> Sequence[Mapping[str, Any]]:
        """Accounts matching @query (AccountInfo, e.g. with o=DETAILS)."""
        return await self.get(
            "a/accounts/", [("q", query), ("n", limit), *(("o", o) for o in options)]
        )

    async def comments(self, number: int) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        """The published comments of change @number, all patchsets, by file."""
        return await self.get(f"a/changes/{number}/comments")

    async def drafts(self, number: int) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        """My unpublished comments on change @number, all patchsets, by file."""
        return await self.get(f"a/changes/{number}/drafts")

    async def save_draft(
        self,
        number: int,
        draft: Mapping[str, Any],
        *,
        revision: Revision = "current",
        draft_id: str = "",
    ) -> Mapping[str, Any]:
        """Creates @draft (a CommentInput) on @revision, or updates the one @draft_id."""
        path = f"a/changes/{number}/revisions/{revision}/drafts"
        return await self.put(f"{path}/{quote(draft_id, safe='')}" if draft_id else path, draft)

    async def delete_draft(
        self, number: int, draft_id: str, *, revision: Revision = "current"
    ) -> None:
        await self.delete(
            f"a/changes/{number}/revisions/{revision}/drafts/{quote(draft_id, safe='')}"
        )

    async def review(
        self, number: int, review: Mapping[str, Any], *, revision: Revision = "current"
    ) -> Mapping[str, Any]:
        """Posts @review (a ReviewInput: message, labels, comments, drafts=...)."""
        return await self.post(f"a/changes/{number}/revisions/{revision}/review", body=review)

    async def revision(
        self, number: int, *, revision: Revision = "current", options: Sequence[str] = ()
    ) -> Mapping[str, Any]:
        """RevisionInfo of @revision, with the change @options (e.g. DOWNLOAD_COMMANDS)."""
        return await self.get(
            f"a/changes/{number}/revisions/{revision}", [("o", o) for o in options]
        )

    async def mergeable(self, number: int, *, revision: Revision = "current") -> bool:
        """Whether @revision merges without conflicts (one request per change: the
        query endpoint can't answer it). An answer without the flag counts as not
        mergeable: a tool may offer Submit on it."""
        answer: Mapping[str, Any] = await self.get(
            f"a/changes/{number}/revisions/{revision}/mergeable"
        )
        return bool(answer.get("mergeable", False))

    async def files(
        self, number: int, *, revision: Revision = "current", base: None | int = None
    ) -> Mapping[str, Mapping[str, Any]]:
        """FileInfo per path of @revision, against its parent or patchset @base."""
        return await self.get(f"a/changes/{number}/revisions/{revision}/files", [("base", base)])

    async def reviewed_files(self, number: int, *, revision: Revision = "current") -> Sequence[str]:
        """The paths of @revision I marked reviewed."""
        # a bare flag: aiohttp would send params as "reviewed=", Gerrit wants "reviewed"
        return await self.get(f"a/changes/{number}/revisions/{revision}/files/?reviewed")

    async def set_reviewed(
        self, number: int, path: str, *, reviewed: bool, revision: Revision = "current"
    ) -> None:
        request = f"a/changes/{number}/revisions/{revision}/files/{quote(path, safe='')}/reviewed"
        if reviewed:
            await self.put(request)
        else:
            await self.delete(request)

    async def file_diff(
        self, number: int, path: str, *, revision: Revision = "current", base: None | int = None
    ) -> Mapping[str, Any]:
        """DiffInfo of @path in @revision, whole file (context=ALL), against its parent or
        patchset @base."""
        return await self.get(
            f"a/changes/{number}/revisions/{revision}/files/{quote(path, safe='')}/diff",
            [("context", "ALL"), ("base", base)],
        )

    async def submit(self, number: int) -> Mapping[str, Any]:
        return await self.post(f"a/changes/{number}/submit")

    async def rebase(self, number: int, *, base: None | str = None) -> Mapping[str, Any]:
        """Rebases change @number onto its parent change's patchset, or with @base onto
        that commit ("" for the branch head)."""
        return await self.post(
            f"a/changes/{number}/rebase", body={} if base is None else {"base": base}
        )

    async def set_work_in_progress(self, number: int, *, wip: bool) -> None:
        await self.post(f"a/changes/{number}/{'wip' if wip else 'ready'}")

    async def abandon(self, number: int) -> Mapping[str, Any]:
        return await self.post(f"a/changes/{number}/abandon")

    async def restore(self, number: int) -> Mapping[str, Any]:
        return await self.post(f"a/changes/{number}/restore")

    async def set_commit_message(self, number: int, message: str) -> None:
        """A new patchset with @message; the change's current revision stays the base."""
        await self.put(f"a/changes/{number}/message", {"message": message})

    async def add_reviewer(
        self, number: int, reviewer: str, *, state: Literal["REVIEWER", "CC"] = "REVIEWER"
    ) -> Mapping[str, Any]:
        """Adds @reviewer (account or group) as REVIEWER or CC."""
        return await self.post(
            f"a/changes/{number}/reviewers", body={"reviewer": reviewer, "state": state}
        )

    async def remove_reviewer(self, number: int, account: str) -> None:
        await self.delete(f"a/changes/{number}/reviewers/{quote(account, safe='')}")

    async def add_to_attention_set(self, number: int, user: str, *, reason: str) -> None:
        await self.post(f"a/changes/{number}/attention", body={"user": user, "reason": reason})

    async def remove_from_attention_set(self, number: int, user: str, *, reason: str) -> None:
        await self.post(
            f"a/changes/{number}/attention/{quote(user, safe='')}/delete",
            body={"reason": reason},
        )

    async def code_owners(  # noqa: PLR0913 - keyword-only scope arguments
        self,
        path: str,
        *,
        project: str,
        branch: str,
        change: None | int = None,
        revision: str = "current",
        limit: int = 10,
    ) -> Sequence["CodeOwner"]:
        """The code owners of @path in @project on @branch, or - with @change - as of that
        change's @revision, so OWNERS edits made in the change count. One request either
        way: o=DETAILS carries the accounts' names and emails inline."""
        scope = (
            f"a/changes/{change}/revisions/{quote(revision, safe='')}"
            if change is not None
            else f"a/projects/{quote(project, safe='')}/branches/{quote(branch, safe='')}"
        )
        answer: Mapping[str, Any] = await self.get(
            f"{scope}/code_owners/{quote(path, safe='')}",
            params={"limit": limit, "o": "DETAILS"},
        )
        return [CodeOwner.model_validate(raw) for raw in answer.get("code_owners", [])]

    async def _parse_response[T](self, response: ClientResponse) -> T:
        # fixme(frans): response.raise_for_status()
        if (raw_response := await response.text()).startswith(")]}'\n"):
            try:
                # first 5 bytes are a XSSI protection prefix we have to get rid of
                return cast("T", json.loads(raw_response[5:]))
            except json.decoder.JSONDecodeError:
                print(raw_response, file=sys.stderr)
                raise
        return cast("T", raw_response)


class RemoteGerritRepo:
    """A branch of a project on Gerrit. What has been read is kept in a cache file per project and
    branch, which is valid for one commit of the branch."""

    class _Cache(GerritBase):
        commit_id: str
        files: None | Sequence[str] = None
        owners_files: None | Sequence[str] = None
        contents: MutableMapping[str, str] = {}

    def __init__(
        self,
        gerrit_client: GerritClient,
        project: str,
        branch: str,
        *,
        cache_dir: Path = DEFAULT_REPO_CACHE_DIR,
    ) -> None:
        """Files are read from @branch of @project, cached in a file in @cache_dir"""
        self._gerrit_client = gerrit_client
        self._project = project
        self._branch = branch
        self._cache_file = cache_dir / f"{quote(project, safe='')}@{quote(branch, safe='')}.json"
        self._cache = RemoteGerritRepo._Cache(commit_id="")

    @property
    def commit_id(self) -> str:
        """The branch tip read by load_cache(), empty before"""
        return self._cache.commit_id

    async def load_cache(self, mode: str) -> None:
        """Starts over at the current branch tip. Files are taken from the cache file if it belongs
        to that commit (@mode "auto") or regardless of the commit (@mode "always")."""
        self._cache = RemoteGerritRepo._Cache(
            commit_id=await self._gerrit_client.commit_id(self._project, self._branch)
        )

        if mode == "never":
            return

        with suppress(FileNotFoundError, json.JSONDecodeError):
            log().info("load local repository file cache..")
            with self._cache_file.open() as f:
                try:
                    cached = RemoteGerritRepo._Cache.model_validate(json.load(f))
                except ValidationError:
                    raise RuntimeError(f"{self._cache_file} seems to be invalid") from None

            if mode == "always" or cached.commit_id == self._cache.commit_id:
                self._cache = cached
                log().info(
                    f"{len(self._cache.contents)} files loaded from cache file (commit={cached.commit_id[:6]})"
                )
                return
            log().info(
                "commit ID %s from cache does not match current commit id %s => reload",
                cached.commit_id[:6],
                self._cache.commit_id[:6],
            )

    def persist_cache(self) -> None:
        """Does nothing before load_cache(), which would replace the cache file with an empty one"""
        if not self._cache.commit_id:
            return
        self._cache_file.parent.mkdir(parents=True, exist_ok=True)
        # An interrupted write must not leave a truncated cache file behind
        with NamedTemporaryFile("w", dir=self._cache_file.parent, delete=False) as f:
            f.write(self._cache.model_dump_json(indent=2))
        Path(f.name).replace(self._cache_file)

    async def list_files(self) -> Sequence[str]:
        if self._cache.files is None:
            self._cache.files = await self._gerrit_client.list_files(self._project, self._branch)
        return self._cache.files

    async def list_owners_files(self) -> Sequence[str]:
        """Uses the official code-owners endpoint unless USE_GERRIT_FALLBACK is set"""
        if self._cache.owners_files is None:
            if USE_GERRIT_FALLBACK:
                log().warning("fetch OWNERS files via gitiles API..")
                config_files = await self.list_files()
            else:
                log().debug("fetch OWNERS files..")
                config_files = await self._gerrit_client.get(
                    f"a/projects/{quote(self._project, safe='')}"
                    f"/branches/{quote(self._branch, safe='')}"
                    f"/code_owners.config_files/"
                )
            self._cache.owners_files = [path for path in config_files if path.endswith("OWNERS")]
        return self._cache.owners_files

    async def file_content(self, file_path: str) -> str:
        if (key := file_path.lstrip("/")) not in self._cache.contents:
            self._cache.contents[key] = await self._gerrit_client.repo_file_content(
                key, self._project, self._branch
            )
        return self._cache.contents[key]


class CodeOwnersClient:
    """Provides information about code ownership and components based on Gerrit OWNERS files
    and component-info.toml files.
    While the implementation herein is based on custom inference rather than relying on the official
    Gerrit Code Owners REST API endpoints
    (see https://android-review.googlesource.com/plugins/code-owners/Documentation/rest-api.html)
    it still needs to return the same information as the plugin is being used in Gerrit for suggesting
    reviewers.
    """

    class Entry(GerritBase):
        """Reflects one entry in an OWNERS file, which can be either a directory or a per-file entry."""

        # note: currently we use `noparent` for validation only (we expect it to be set on all entries)
        #       but it's not taken into account when it comes to path -> component mapping
        noparent: bool = False
        components: set[str] = set()

    def __init__(self, gerrit_client: GerritClient, project: str, branch: str) -> None:
        """Initialize the Gerrit Code Owners client.

        Args:
            gerrit_client: Client of the Gerrit instance to query
            project: Gerrit project name
            branch: Branch name
        """
        self._gerrit_client = gerrit_client
        self._project = project
        self._branch = branch
        self._repo = RemoteGerritRepo(gerrit_client, project, branch)
        self._component_root_directory = "component_owners/"
        self._reset_ownership()

    async def __aenter__(self) -> "CodeOwnersClient":
        """Does nothing - populating ownership data is explicitly triggered by initialize_data()
        to have better control over when we do it"""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Persists the cached repository files to file when exiting the context"""
        self._repo.persist_cache()

    async def initialize_data(self, *, cache_mode: str) -> None:
        await self._repo.load_cache(cache_mode)
        # Ownership inferred so far may stem from other files
        self._reset_ownership()
        # For now we assert we always need component details, so we load them all right away
        # Also, not all components might be referenced by OWNERS files, so pre-fetching independently from OWNERS files
        # is required anyway
        await self._ensure_all_components_loaded()

    async def commit_id(self) -> str:
        """Returns the remote commit ID ownership data is based on."""
        return self._repo.commit_id

    async def all_remote_files(self) -> Sequence[str]:
        return await self._repo.list_files()

    async def all_remote_paths(self) -> Sequence[str]:
        all_file_paths = await self.all_remote_files()
        return sorted(
            {
                "/".join(split_path[:pi])
                for file_path in all_file_paths
                for split_path in (file_path.split("/"),)
                for pi in range(len(split_path), 0, -1)
            }
        )

    async def get_log(self, file_path: str, since: datetime | date) -> Sequence[GerritCommit]:
        log().debug("fetching log for %s since %s", file_path, since)
        return await self._gerrit_client.get_log(file_path, since, self._project, self._branch)

    async def all_code_owners_config_files(self) -> Sequence[str]:
        """Get list of code owners configuration files using the official endpoint.
        Returns:
            List of file paths that are code owners configuration files
        """
        return await self._repo.list_owners_files()

    async def all_components_info(
        self, *, with_code_locations: bool = False
    ) -> Mapping[str, Component]:
        """Get comprehensive component data using the code_owners.config_files endpoint.

        This method:
        1. Uses the official endpoint to get all config files
        2. Parses component names from self._component_root_directory paths
        3. Retrieves owner and member information for each component
        4. Extracts meta information from comments in OWNERS_DEFINITION files
        5. Returns a cohesive data structure

        Args:
            branch: Branch name

        Returns:
            Dictionary with component names as keys and component data as values.
            Each component data includes 'owners', 'members', 'definition_file', 'all_emails',
            and 'meta_info' keys. The 'meta_info' contains 'description' and 'raw_comments'
            parsed from the beginning comments of the OWNERS_DEFINITION file.
        """
        await self._ensure_all_components_loaded()
        if with_code_locations:
            await self._ensure_all_entries_loaded()
        return self._components

    async def code_locations(self, component_name: str) -> None | Sequence[str]:
        """List all paths that belong to a specific component.
        Args:
            component_name: Name of the component
        Returns:
            List of directory paths that belong to the component
        """
        await self._ensure_all_entries_loaded()
        return (await self._component_details(component_name)).code_location

    async def component_for_path(self, file_path: str) -> str | None:
        """Get the component that owns a specific file path.

        This method finds the most specific OWNERS file that applies to the given path
        and extracts the component name from its content.

        Args:
            file_path: Path to the file (e.g., "core_component/core_file.py")
            branch: Branch name
        Returns:
            Component name if found, None if no component owns the path
        """
        await self._ensure_all_entries_loaded()
        return ", ".join(self._query(file_path)[1]) or None

    async def owners_for(
        self, file_path: str, *, change: None | int = None, revision: str = "current"
    ) -> Sequence[CodeOwner]:
        """The code owners of @file_path on this client's branch, or as of @change's
        @revision (see GerritClient.code_owners). One request: no per-owner lookups."""
        return await self._gerrit_client.code_owners(
            file_path,
            project=self._project,
            branch=self._branch,
            change=change,
            revision=revision,
            limit=999,
        )

    async def check(
        self,
        *,
        email: str,
        path: str,
        change: None | str = None,
        user: None | str = None,
    ) -> Sequence[Mapping[str, Any]]:
        return await self._gerrit_client.get(
            f"a/projects/{quote(self._project, safe='')}"
            f"/branches/{quote(self._branch, safe='')}"
            f"/code_owners.check/",
            params={"email": email, "path": path, "change": change, "user": user},
        )

    async def check_config(self) -> None:
        """Runs the code_owners.check_config endpoint and complains about all findings"""
        check_config_result = cast(
            "Mapping[str, Mapping[str, Sequence[Mapping[str, str]]]]",
            await self._gerrit_client.post(
                f"a/projects/{quote(self._project, safe='')}/code_owners.check_config"
            ),
        )
        fatal_errors = [
            f"{branch}:{file_path} - {issue.get('message', 'Unknown error')}"
            for branch, files in check_config_result.items()
            for file_path, issues in files.items()
            for issue in issues
            if issue.get("status") == "FATAL"
        ]
        if fatal_errors:
            for error in fatal_errors:
                log().warning(error)
            raise ValueError(
                "Fatal errors detected in Gerrit Code Owners configuration. "
                "Please resolve these issues before using the client."
            )

    async def project_config(self) -> Mapping[str, Any]:
        return await self._gerrit_client.get(
            f"a/projects/{quote(self._project, safe='')}/code_owners.project_config"
        )

    async def branch_config(self) -> Sequence[Mapping[str, Any]]:
        return await self._gerrit_client.get(
            f"a/projects/{quote(self._project, safe='')}"
            f"/branches/{quote(self._branch, safe='')}"
            f"/code_owners.branch_config"
        )

    async def config_for(self, path: str) -> Sequence[Mapping[str, Any]]:
        # https://android-review.googlesource.com/plugins/code-owners/Documentation/config.html#pluginCodeOwnersEnableExperimentalRestEndpoints
        return await self._gerrit_client.get(
            f"a/projects/{quote(self._project, safe='')}"
            f"/branches/{quote(self._branch, safe='')}"
            f"/code_owners.config/{quote(path, safe='')}"
        )

    def _reset_ownership(self) -> None:
        self._components: MutableMapping[str, Component] = {}
        self._all_components_loaded = False  # set only if _all_ components loaded
        # this maps `OWNERS-directory` -> (`per-file pattern` -> [`Component``])
        self._entries: Mapping[str, Mapping[str, CodeOwnersClient.Entry]] = {}

    async def _component_details(self, identifier: str) -> Component:
        """Reads OWNERS_DEFINITION and component_info.toml"""
        component_id, definition_file = (
            (identifier.rsplit("/", maxsplit=2)[-2], identifier)
            if "/" in identifier
            else (identifier, f"{self._component_root_directory}/{identifier}/OWNERS_DEFINITION")
        )

        if component_id not in self._components:
            definition_file_content = await self._repo.file_content(definition_file)

            owners_emails = [
                line
                for raw in definition_file_content.splitlines()
                if (line := raw.split("#", 1)[0].strip())
            ]
            meta_info = tomllib.loads(
                await self._repo.file_content(
                    f"{definition_file.rsplit('/', maxsplit=1)[0]}/component_info.toml"
                )
            )
            self._components[component_id] = Component(
                component_id=component_id,
                display_name=meta_info.get("display_name") or None,
                previous_name=meta_info.get("previous_name") or None,
                type=meta_info["type"],
                description=meta_info["description"],
                has_support_component=meta_info.get("has_support_component") or False,
                members_required=meta_info["members_required"],
                code_location=[],
                external_code_location=meta_info.get("external_code_location") or None,
                component_owner_email=owners_emails[0],
                code_owners_email=owners_emails[1:],
                product_managers=meta_info.get("product_managers", ()),
                tier=meta_info.get("tier"),
            )

        return self._components[component_id]

    async def _ensure_all_components_loaded(self) -> None:
        # components can be partially loaded, so we skip
        if self._all_components_loaded:
            return

        for definition_file in (
            path for path in (await self._repo.list_files()) if path.endswith("OWNERS_DEFINITION")
        ):
            log().debug((await self._component_details(definition_file)).dump_rich())
        self._all_components_loaded = True

    async def _ensure_all_entries_loaded(self) -> Iterable[str]:
        # in case we have one entry we have them all..
        if self._entries:
            return []

        issues: list[str] = []
        entries: MutableMapping[str, MutableMapping[str, CodeOwnersClient.Entry]] = defaultdict(
            lambda: defaultdict(CodeOwnersClient.Entry)
        )
        for owners_file in sorted(await self._repo.list_owners_files()):
            file_directory = owners_file.rsplit("/", maxsplit=1)[0]
            content = await self._repo.file_content(owners_file)
            for line in (
                clean for raw in content.splitlines() if (clean := raw.split("#", 1)[0].strip())
            ):
                # Whitespace is handled as in Gerrit's find-owners parser.
                if per_file := re.fullmatch(r"per-file\s+([^=]*)=(.*)", line):
                    globs = per_file[1].strip()
                    # Gerrit rejects empty globs, and prefixed with `**/` one would match any path.
                    if not re.fullmatch(r"[^\s,=]+(\s*,\s*[^\s,=]+)*", globs):
                        issues.append(f"Invalid line in {owners_file}: {line!r}")
                        continue
                    pattern, rule = ",".join(re.split(r"\s*,\s*", globs)), per_file[2].strip()
                else:
                    pattern, rule = "", line
                issues.extend(
                    f"{owners_file}: `per-file` glob starting with `/` never matches: {glob}"
                    for glob in pattern.split(",")
                    if glob.startswith("/")
                )
                issues.extend(
                    f"{owners_file}: invalid `per-file` glob never matches: {glob}"
                    for glob in pattern.split(",")
                    if _glob_regex(glob) is None
                )

                if re.fullmatch(r"set\s+noparent", rule):
                    entries[file_directory][pattern].noparent = True
                    continue

                if not (definition_match := re.fullmatch(r"file:\s*/(.*/OWNERS_DEFINITION)", rule)):
                    issues.append(f"Invalid line in {owners_file}: {line!r}")
                    continue
                try:
                    component = await self._component_details(definition_match[1])
                except FileNotFoundError:
                    # Skip the line entirely, as if it were absent.
                    issues.append(f"{owners_file}: file not found: {line}")
                    continue
                entries[file_directory][pattern].components.add(component.component_id)
                component.code_location = [
                    *(component.code_location or []),
                    f"{file_directory}/{pattern}".rstrip("/"),
                ]
        self._entries = entries
        return issues

    def _query(self, file_path: str) -> tuple[None | str, Sequence[str], Sequence[str]]:
        # start with full path and then go up directory by directory, checking for matching entries
        for i in range(len(split_path := f"/{file_path.strip('/')}".split("/")), 0, -1):
            if entries := self._entries.get(composite_path := "/".join(split_path[:i])):
                relative_path = PurePosixPath("/".join(split_path[i:]))
                # check all pattern, with "" being the whole directory as the last one
                for per_file_path, entry in sorted(entries.items(), reverse=True):
                    if not per_file_path or _matches_per_file_pattern(relative_path, per_file_path):
                        return (
                            f"{composite_path}:{per_file_path}",
                            sorted(entry.components),
                            [
                                mail
                                for component_id in entry.components
                                for component in (self._components[component_id],)
                                for mail in (
                                    component.component_owner_email,
                                    *(component.code_owners_email or []),
                                )
                            ],
                        )
        return None, [], []


def _matches_per_file_pattern(relative_path: PurePosixPath, pattern: str) -> bool:
    """Whether a `per-file` pattern matches a path relative to the OWNERS file's directory

    Follows Gerrit's find-owners backend: the pattern is a comma-separated list of globs, each
    implicitly prefixed with `{**/,}`, so it applies in all subdirectories as well.
    """
    return any(
        (regex := _glob_regex(glob)) is not None
        and re.fullmatch(f"(?:.*/)?(?:{regex})", relative_path.as_posix()) is not None
        for glob in pattern.split(",")
    )


def _glob_regex(glob: str) -> None | str:
    """The regular expression for @glob in Java NIO's glob syntax, which Gerrit matches paths
    with, or None if Java rejects @glob, in which case Gerrit never matches it"""
    try:
        re.compile(regex := _translate_glob(glob))
    except (ValueError, re.error):
        return None
    return regex


def _translate_glob(glob: str) -> str:
    regex = []
    in_group = False
    for token in re.findall(r"\\.|\*\*|\[[^\]]*\]|.", glob, flags=re.DOTALL):
        match token:
            case "\\" | "[":
                raise ValueError("nothing to escape or class not closed")
            case "**" | "*" | "?":
                regex.append({"**": ".*", "*": "[^/]*", "?": "[^/]"}[token])
            case "{" if in_group:
                raise ValueError("groups do not nest")
            case "{":
                in_group = True
                regex.append("(?:")
            case "," if in_group:
                regex.append("|")
            case "}" if in_group:
                in_group = False
                regex.append(")")
            case _ if token.startswith("["):
                regex.append(_class_regex(token[1:-1]))
            case _:  # a character, possibly escaped
                regex.append(re.escape(token[-1]))
    if in_group:
        raise ValueError("group not closed")
    return "".join(regex)


def _class_regex(members: str) -> str:
    if "/" in members:
        raise ValueError("a class never matches the separator")
    negation = "^" if members.startswith("!") else ""
    escaped = re.sub(r"[\\\[^&~|]", r"\\\g<0>", members.removeprefix("!"))
    return f"(?!/)[{negation}{escaped}]"


def gerrit_env_vars(cli_args: Args) -> None | tuple[str, str]:
    """Returns the (username, token) environment variable names from @cli_args if both given"""
    if (username_var := cli_args.gerrit_username_var) and (
        token_var := cli_args.gerrit_api_token_var
    ):
        return username_var, token_var
    return None


def select_credentials(cli_args: Args) -> tuple[str, str, str]:
    """Returns `(gerrit_url, username, token)` for the Gerrit instance given by @cli_args.

    Credentials are resolved via the shared mechanism (environment, ~/.netrc, keyring,
    interactive prompt) - see `cwz.credentials.resolve_credentials`.
    """
    username, password = resolve_credentials(
        service="Gerrit",
        url=cli_args.gerrit_url,
        env_vars=gerrit_env_vars(cli_args),
        store=bool(cli_args.store_credentials),
        token_hint=f"{cli_args.gerrit_url}/settings/#HTTPCredentials",
    )
    return cli_args.gerrit_url, username, password


async def aselect_credentials(cli_args: Args, prompt: CredentialPrompt) -> tuple[str, str, str]:
    """Like `select_credentials`, but obtains missing credentials via the async @prompt
    (e.g. a TUI dialog) rather than a terminal prompt - see `cwz.credentials.aresolve_credentials`.
    """
    username, password = await aresolve_credentials(
        service="Gerrit",
        url=cli_args.gerrit_url,
        prompt=prompt,
        env_vars=gerrit_env_vars(cli_args),
        store=bool(cli_args.store_credentials),
        token_hint=f"{cli_args.gerrit_url}/settings/#HTTPCredentials",
    )
    return cli_args.gerrit_url, username, password


def apply_common_gerrit_cli_args(parser: ArgumentParser) -> ArgumentParser:
    """Populates given @parser with arguments needed for a Gerrit connection"""
    parser.add_argument("--gerrit-url", type=str, default=DEFAULT_GERRIT_URL)
    parser.add_argument("--project-name", type=str, default=DEFAULT_PROJECT_NAME)
    parser.add_argument("--branch", type=str, default=DEFAULT_BRANCH)
    parser.add_argument("--gerrit-username-var", type=str)
    parser.add_argument("--gerrit-api-token-var", type=str)
    parser.add_argument("--store-credentials", type=str, help="Store credentials in local keyring")
    return parser


def apply_code_owner_cli_args(parser: ArgumentParser) -> ArgumentParser:
    """Populates given @parser with arguments needed for a Gerrit connection"""
    apply_common_gerrit_cli_args(parser)
    parser.add_argument(
        "--cache-mode", type=str, default="auto", choices=["auto", "always", "never"]
    )
    return parser


def with_gerrit_client(
    *, populate: bool = True
) -> Callable[
    [Callable[..., Coroutine[Any, Any, ReturnT]]],
    Callable[..., Coroutine[Any, Any, ReturnT]],
]:
    """Provides an entrypoint function with a GerritClient and a CodeOwnersClient instance"""

    def decorator(
        func: Callable[..., Coroutine[Any, Any, ReturnT]],
    ) -> Callable[..., Coroutine[Any, Any, ReturnT]]:
        func_params = set(inspect.signature(func).parameters)

        @wraps(func)
        async def _with_gerrit_client(cli_args: Args, status: Status, **kwargs: object) -> ReturnT:
            gerrit_url, username, password = select_credentials(cli_args)

            log().debug("authenticate on %s using username=%s", gerrit_url, username)
            status.start()
            status.update(f"authenticate at {gerrit_url}..")
            async with GerritClient(gerrit_url, username, password) as gerrit_client:
                async with CodeOwnersClient(
                    gerrit_client, cli_args.project_name, branch=cli_args.branch
                ) as owners_client:
                    if populate:
                        cache_mode_hint = (
                            "- use --cache-mode=always for faster repeated calls"
                            if cli_args.cache_mode == "auto"
                            else ""
                        )
                        status.update(
                            f"populate code-owners data (cache-mode is {cli_args.cache_mode!r}{cache_mode_hint}).."
                        )
                        await owners_client.initialize_data(cache_mode=cli_args.cache_mode)

                    available: dict[str, Any] = {
                        "cli_args": cli_args,
                        "status": status,
                        "gerrit_client": gerrit_client,
                        "owners_client": owners_client,
                        **kwargs,
                    }
                    log().debug("call %s", func.__name__)
                    status.stop()
                    return await func(**{k: v for k, v in available.items() if k in func_params})

        return _with_gerrit_client

    return decorator


async def demo_fetch_open_reviews() -> None:
    """Example: list all own open reviews"""
    query = {
        # "reviewer": "self",
        # "-owner": "self",
        "owner": "self",
        "status": "open",
        # "status": "closed",
    }

    # query for open reviews
    query = {
        # "reviewer": "self",
        # "-owner": "self",
        "attention": "self",
        "status": "open",
    }
    # accounts = {}

    if (creds := credentials_from_netrc(urlparse(GERRIT_URL).netloc)) is None:
        return

    username, password = creds

    async with GerritClient(url=GERRIT_URL, username=username, password=password) as gerrit_client:
        async for change in gerrit_client.fetch_changes(query):
            owner = await gerrit_client.get_account(change.owner)
            reviewers = await gerrit_client.change_reviewers(change)
            print(
                f"[link ={GERRIT_URL}/c/{change.project}/+/{change.number}]{change.project}/{change.branch} {change.change_id[:10]}/{change.number}[/link]"
                f" - O: {owner.name}"
                f" - [bold red]{change.subject}[/]"
                f" - R: {', '.join(f'{r.name}' for r in reviewers)}"
            )
            # print(yaml.dump(change))


async def demo_show_code_owners_info() -> None:
    """Example: use some of the Gerrit API wrappers"""
    if (creds := credentials_from_netrc(urlparse(GERRIT_URL).netloc)) is None:
        return

    username, password = creds

    async with GerritClient(GERRIT_URL, username, password) as gerrit_client:
        owners_client = CodeOwnersClient(gerrit_client, DEFAULT_PROJECT_NAME, branch=DEFAULT_BRANCH)
        print(await owners_client.project_config())
        # await owners_client.check_config()
        # for owners_file in await owners_client.all_code_owners_config_files(DEFAULT_BRANCH):
        #    owners_file_content = await gerrit_client.repo_file_content(
        #        owners_file, DEFAULT_PROJECT_NAME, DEFAULT_BRANCH
        #    )
        #    print(owners_file, len(owners_file_content))

        # print(await owners_client.all_components_data(DEFAULT_BRANCH))
        # print(await owners_client.component_for_path("mixed_component/core_part", DEFAULT_BRANCH))
        # print(await owners_client.code_locations("core_component", DEFAULT_BRANCH))
        # print(await owners_client.owners_for("mixed_component/core_part", DEFAULT_BRANCH))
        # print(await owners_client.component_owners_and_members("core_component", DEFAULT_BRANCH))
        # print(await owners_client.branch_config(DEFAULT_BRANCH))
        # print(await owners_client.check(branch=DEFAULT_BRANCH, email="andreas.boesl@checkmk.de", path="mixed_component/core_part"))
        # print(await owners_client.config_for(path="mixed_component/core_part", branch=DEFAULT_BRANCH))


if __name__ == "__main__":
    GERRIT_URL, DEFAULT_PROJECT_NAME = "https://review.lan.tribe29.com", "check_mk"
    # GERRIT_URL, DEFAULT_PROJECT_NAME = "http://localhost:8080", "test-project"

    DEFAULT_BRANCH = "master"

    # asyncio.run(demo_show_code_owners_info())
    asyncio.run(demo_fetch_open_reviews())
