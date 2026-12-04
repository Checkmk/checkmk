#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any, misc, redundant-expr"

"""Provides access to a Gerrit instance with some convenience functionality"""

import asyncio
import base64
import inspect
import json
import logging
import sys
from argparse import ArgumentParser
from argparse import Namespace as Args
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Callable,
    Coroutine,
    Iterable,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, UTC
from functools import wraps
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Any, cast, get_args, Literal, Self, TypeVar  # fixme(frans): remove cast
from urllib.parse import quote, urljoin, urlparse

# from aiohttp.http_exceptions import HttpBadRequest
import aiohttp
from aiohttp import ClientResponse
from credentials_utils.credentials import (
    credentials_from_netrc,
    resolve_credentials,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    Json,
    ValidationError,
)
from rich.status import Status

_ReturnT = TypeVar("_ReturnT")
# query parameters: pairs repeat a key (q=a&q=b), a Mapping can't; None values are dropped
Params = Mapping[str, str | int | None] | Sequence[tuple[str, str | int | None]]
Revision = int | str  # a patchset number, a commit, or "current"
CacheMode = Literal["auto", "always", "never"]

DEFAULT_GERRIT_URL = "https://review.lan.tribe29.com"
DEFAULT_BRANCH = "master"
DEFAULT_PROJECT_NAME = "check_mk"
DEFAULT_REPO_CACHE_DIR = Path("~/.cache/cwz/gerrit-repo-files").expanduser()


def _log() -> logging.Logger:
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
    status: str | None = None
    avatars: list[GerritAccountAvatar] = Field(default_factory=list)  # no avatar plugin: none
    email: str | None = None
    display_name: str | None = None


class GerritReviewer(GerritAccount):
    approvals: dict[str, str] | None = None  #': {'Code-Review': ' 0', 'Verified': ' 0'},
    tags: list[Literal["SERVICE_USER"]] | None = None
    status: str | None = None  # "Developer"


class GerritUser(GerritBase):
    account_id: int = Field(..., alias="_account_id")


class GerritAttentionSet(GerritBase):
    account: GerritUser
    last_update: datetime
    reason: str
    reason_account: GerritUser | None = None


class GerritSubmitRecordLabel(GerritBase):
    label: str
    status: str
    applied_by: GerritUser | None = None


class GerritSubmitRecord(GerritBase):
    rule_name: str | None = None
    status: Literal["NOT_READY", "OK", "CLOSED"]
    labels: list[GerritSubmitRecordLabel] | None = None
    requirements: list[Mapping[str, str]] | None = None


class GerritRevisionCommit(GerritBase):
    """A revision's commit as o=CURRENT_COMMIT adds it (no sha, no tree: unlike GerritCommit)"""

    message: str
    parents: Sequence[Mapping[str, Any]] = ()  # {commit: <sha>, subject: ...}


class GerritRevision(GerritBase):
    number: int = Field(..., alias="_number")
    ref: str
    description: str | None = None
    conflicts: Mapping[str, bool | str] | None = None
    kind: Literal[
        "REWORK",
        "TRIVIAL_REBASE",
        "TRIVIAL_REBASE_WITH_MESSAGE_UPDATE",
        "MERGE_FIRST_PARENT_UPDATE",
        "NO_CODE_CHANGE",
        "NO_CHANGE",
    ]
    created: datetime
    uploader: GerritUser
    fetch: Mapping[str, Mapping[str, str]]
    branch: str
    commit: GerritRevisionCommit | None = None


class GerritChangeMessage(GerritBase):
    """One message on a change (o=MESSAGES): a vote, comments posted, a new patch set"""

    author: GerritUser | None = None  # none for Gerrit's own
    date: datetime
    message: str


class GerritChange(GerritBase):
    number: int = Field(..., alias="_number")
    change_id: str
    owner: GerritUser
    subject: str
    project: str
    branch: str
    current_revision: str | None = None
    revisions: Mapping[str, GerritRevision] | None = None

    full_branch: str
    status: Literal["NEW", "MERGED", "ABANDONED"]
    created: datetime
    updated: datetime
    submitted: datetime | None = None
    id: str  # unique id := <project>~<number>
    virtual_id_number: int  # same as number
    triplet_id: str
    hashtags: list[str]
    submit_type: Literal["REBASE_IF_NECESSARY", "MERGE_IF_NECESSARY"] | None = None
    insertions: int
    deletions: int
    total_comment_count: int
    unresolved_comment_count: int
    has_review_started: bool
    meta_rev_id: str
    current_revision_number: int
    requirements: list[Mapping[str, str]]
    submit_records: list[GerritSubmitRecord]
    removed_from_attention_set: dict[str, GerritAttentionSet] | None = None
    attention_set: dict[str, GerritAttentionSet] | None = None
    work_in_progress: bool | None = None
    submission_id: str | None = None
    submitter: GerritUser | None = None
    topic: str | None = None
    more_changes: bool | None = Field(default=None, alias="_more_changes")
    revert_of: int | None = None
    cherry_pick_of_patch_set: int | None = None
    cherry_pick_of_change: int | None = None
    is_private: bool | None = None
    submittable: bool | None = None  # with o=SUBMITTABLE
    labels: Mapping[str, Mapping[str, Any]] | None = None  # with o=LABELS
    submit_requirements: list[Mapping[str, Any]] | None = None  # with o=SUBMIT_REQUIREMENTS
    messages: list[GerritChangeMessage] | None = None  # with o=MESSAGES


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
        return datetime.strptime(text.rsplit(" ", 1)[0], "%a %b %d %H:%M:%S %Y")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S")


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
    tree_diff: Sequence[Mapping[str, int | str]] | None = None
    parents: list[str]


class CodeOwnerAccount(GerritBase):
    """An account as the code-owners plugin returns it with o=DETAILS."""

    account_id: int = Field(..., alias="_account_id")
    name: str | None = None
    email: str | None = None
    username: str | None = None


class CodeOwner(GerritBase):
    """One entry of a code-owners answer (CodeOwnerInfo)."""

    account: CodeOwnerAccount

    @property
    def email(self) -> str | None:
        return self.account.email


class GerritClient:
    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        *,
        trace_configs: Sequence[aiohttp.TraceConfig] | None = None,
    ) -> None:
        """Initializes a GerritClient with given credentials. @trace_configs see every
        request the session makes (e.g. a caller's request log)."""
        self.url = url
        self._base = url.rstrip("/") + "/"  # with the slash urljoin keeps a base path
        self._username = username
        self._auth = aiohttp.BasicAuth(self._username, password)
        self._trace_configs = list(trace_configs or ())
        self._session: aiohttp.ClientSession | None = None
        self._accounts: MutableMapping[int, GerritAccount] = {}
        self._cached_file_contents: MutableMapping[tuple[str, str, str], str] = {}

    async def __aenter__(self) -> GerritClient:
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
        cursor: str | None = None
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

    async def repo_file_content(
        self, file_path: str, project: str, branch: str, *, cached: bool = True
    ) -> str:
        """Get the content of a file from Gerrit.

        Args:
            file_path: Path to the file in the repository
            branch: Branch name
            cached: Answer from this client's memory if it read the file before. A
                long-lived client that needs the branch head as it is now passes False.

        Returns:
            File content as string
        """
        if not cached or (file_path, project, branch) not in self._cached_file_contents:
            self._cached_file_contents[file_path, project, branch] = await self._file_content(
                f"a/projects/{quote(project, safe='')}/branches/{quote(branch, safe='')}",
                file_path,
                f"{project}@{branch}",
            )
        return self._cached_file_contents[file_path, project, branch]

    async def commit_file_content(self, file_path: str, project: str, commit: str) -> str:
        """The content of @file_path in @commit of @project"""
        return await self._file_content(
            f"a/projects/{quote(project, safe='')}/commits/{commit}",
            file_path,
            f"{project}@{commit}",
        )

    async def _file_content(self, base: str, file_path: str, where: str) -> str:
        try:
            raw_response = cast(
                "str",
                await self.get(f"{base}/files/{quote(file_path.lstrip('/'), safe='')}/content"),
            )
        except aiohttp.ClientResponseError as exc:
            # astrein: disable=http-status-literal
            if exc.status == 404:
                raise FileNotFoundError(f"File not found in {where}: {file_path}") from exc
            raise
        response_bytes = base64.b64decode(raw_response)
        try:
            return response_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return response_bytes.decode("latin-1")

    async def list_files(self, project: str, commit: str) -> Sequence[str]:
        """Returns list of files in @commit of @project"""
        entries: list[dict[str, str]] = (
            await self.get(
                f"a/plugins/gitiles/{quote(project, safe='')}/+/{commit}/",
                params={"format": "JSON", "recursive": "1", "long": "1"},
            )
        ).get("entries", [])
        return [entry["name"] for entry in entries if entry["type"] == "blob"]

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

    async def fetch_changes(
        self, query: Mapping[str, str] | str, options: Sequence[str] = ()
    ) -> AsyncIterable[GerritChange]:
        """The changes matching @query, with Gerrit's @options (o=CURRENT_COMMIT, ...)"""
        start_index = 0
        while True:
            if not (
                changes := [
                    GerritChange.model_validate(raw)
                    for raw in cast(
                        "list[Mapping[str, str]]",
                        await self.get(
                            "a/changes/",
                            params=[
                                (
                                    "q",
                                    query
                                    if isinstance(query, str)
                                    else " ".join(f"{k}:{v}" for k, v in query.items()),
                                ),
                                ("start", start_index),
                                *(("o", option) for option in options),
                            ],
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
    def _query_pairs(params: Params | None) -> Sequence[tuple[str, str]]:
        """@params as the (key, value) pairs aiohttp encodes, None values dropped: a
        sequence of pairs, unlike a Mapping, can repeat a key (several q=)."""
        pairs = params.items() if isinstance(params, Mapping) else params or ()
        return [(key, str(value)) for key, value in pairs if value is not None]

    async def get[T](self, request: str, params: Params | None = None) -> T:
        assert self._session
        # fixme(frans): check for Authentication required
        query = self._query_pairs(params)
        # astrein: disable=logging-named-placeholder
        _log().debug("GET %s %s", request, query)
        async with self._session.get(
            self._url(request), params=query, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def post[T](
        self,
        request: str,
        params: Params | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> T:
        assert self._session
        # fixme(frans): check for Authentication required
        query = self._query_pairs(params)
        # astrein: disable=logging-named-placeholder
        _log().debug("POST %s %s", request, query)
        async with self._session.post(
            self._url(request), params=query, json=body or {}, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def put[T](self, request: str, body: Mapping[str, Any] | None = None) -> T:
        """PUT @body (JSON) to @request; Gerrit answers some PUTs with an empty body"""
        assert self._session
        # astrein: disable=logging-named-placeholder
        _log().debug("PUT %s", request)
        async with self._session.put(
            self._url(request), json=body, raise_for_status=True
        ) as response:
            return await self._parse_response(response)

    async def delete(self, request: str) -> None:
        """DELETE @request"""
        assert self._session
        # astrein: disable=logging-named-placeholder
        _log().debug("DELETE %s", request)
        async with self._session.delete(self._url(request), raise_for_status=True):
            pass

    # --- changes, comments, drafts, reviews: one call per REST endpoint, answering with
    # --- Gerrit's JSON as it comes (ChangeInfo, CommentInfo, ... - see the REST API
    # --- documentation), for tools that keep the rows as they are. fetch_changes() is the
    # --- same query as GerritChange models. A revision is always the keyword `revision`:
    # --- a patchset number, a commit or "current" (the default).
    async def query(
        self, query: str, *, options: Sequence[str] = (), limit: int | None = None
    ) -> Sequence[Mapping[str, Any]]:
        """The ChangeInfo rows of @query, with the ChangeInfo @options (o=): all of them
        (paging past the server's query limit), or the first @limit."""
        return (await self.query_each([query], options=options, limit=limit))[0]

    async def query_each(
        self, queries: Sequence[str], *, options: Sequence[str] = (), limit: int | None = None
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
        self, queries: Sequence[str], options: Sequence[str], limit: int | None, *, start: int
    ) -> Any:
        params: list[tuple[str, str | int | None]] = [("q", q) for q in queries]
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
        self, number: int, *, revision: Revision = "current", base: int | None = None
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
        self, number: int, path: str, *, revision: Revision = "current", base: int | None = None
    ) -> Mapping[str, Any]:
        """DiffInfo of @path in @revision, whole file (context=ALL), against its parent or
        patchset @base."""
        return await self.get(
            f"a/changes/{number}/revisions/{revision}/files/{quote(path, safe='')}/diff",
            [("context", "ALL"), ("base", base)],
        )

    async def submit(self, number: int) -> Mapping[str, Any]:
        return await self.post(f"a/changes/{number}/submit")

    async def rebase(self, number: int, *, base: str | None = None) -> Mapping[str, Any]:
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

    async def code_owners(
        self,
        path: str,
        *,
        project: str,
        branch: str,
        change: int | None = None,
        revision: str = "current",
        limit: int = 10,
    ) -> Sequence[CodeOwner]:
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
    """A branch of a project on Gerrit, to be used within ``async with``: it is pinned to the
    branch tip at entry, and what has been read is kept in a cache file per project and branch,
    which is valid for one commit of the branch."""

    class _Cache(GerritBase):
        commit_id: str
        files: Sequence[PurePosixPath] | None = None
        contents: MutableMapping[PurePosixPath, str] = {}

    def __init__(
        self,
        gerrit_client: GerritClient,
        project: str,
        branch: str,
        *,
        cache_mode: CacheMode,
        cache_dir: Path = DEFAULT_REPO_CACHE_DIR,
    ) -> None:
        """Files are read from @branch of @project, cached in a file in @cache_dir. That file is
        used if it belongs to the branch tip (@cache_mode "auto"), regardless of the commit
        ("always") or not at all ("never")."""
        self._gerrit_client = gerrit_client
        self._project = project
        self._branch = branch
        self._cache_mode = cache_mode
        self._cache_file = cache_dir / f"{quote(project, safe='')}@{quote(branch, safe='')}.json"
        self._cache = RemoteGerritRepo._Cache(commit_id="")

    @property
    def commit_id(self) -> str:
        """The branch tip read at entry"""
        return self._cache.commit_id

    async def __aenter__(self) -> Self:
        """Starts over at the current branch tip"""
        await self._load_cache()
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        """Writes what has been read to the cache file, also after an error"""
        self._persist_cache()

    async def _load_cache(self) -> None:
        self._cache = RemoteGerritRepo._Cache(
            commit_id=await self._gerrit_client.commit_id(self._project, self._branch)
        )

        if self._cache_mode == "never":
            return

        with suppress(FileNotFoundError, json.JSONDecodeError):
            _log().info("load local repository file cache..")
            with self._cache_file.open() as f:
                try:
                    cached = RemoteGerritRepo._Cache.model_validate(json.load(f))
                except ValidationError:
                    raise RuntimeError(f"{self._cache_file} seems to be invalid") from None

            if self._cache_mode == "always" or cached.commit_id == self._cache.commit_id:
                self._cache = cached
                _log().info(
                    f"{len(self._cache.contents)} files loaded from cache file (commit={cached.commit_id[:6]})"
                )
                return
            # astrein: disable=logging-named-placeholder
            _log().info(
                "commit ID %s from cache does not match current commit id %s => reload",
                cached.commit_id[:6],
                self._cache.commit_id[:6],
            )

    def _persist_cache(self) -> None:
        self._cache_file.parent.mkdir(parents=True, exist_ok=True)
        # An interrupted write must not leave a truncated cache file behind
        with NamedTemporaryFile("w", dir=self._cache_file.parent, delete=False) as f:
            f.write(self._cache.model_dump_json(indent=2))
        Path(f.name).replace(self._cache_file)

    async def list_files(self) -> Sequence[PurePosixPath]:
        if self._cache.files is None:
            self._cache.files = [
                PurePosixPath(path)
                for path in await self._gerrit_client.list_files(self._project, self.commit_id)
            ]
        return self._cache.files

    async def file_content(self, file_path: PurePosixPath) -> str:
        if file_path not in self._cache.contents:
            self._cache.contents[file_path] = await self._gerrit_client.commit_file_content(
                str(file_path), self._project, self.commit_id
            )
        return self._cache.contents[file_path]


class CodeOwnersClient:
    """The endpoints of Gerrit's code-owners plugin for a branch"""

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

    async def owners_for(
        self, file_path: str, *, change: int | None = None, revision: str = "current"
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
        change: str | None = None,
        user: str | None = None,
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
                _log().warning(error)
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


def gerrit_env_vars(cli_args: Args) -> tuple[str, str] | None:
    """Returns the (username, token) environment variable names from @cli_args if both given"""
    if (username_var := cli_args.gerrit_username_var) and (
        token_var := cli_args.gerrit_api_token_var
    ):
        return username_var, token_var
    return None


def select_credentials(cli_args: Args) -> tuple[str, str, str]:
    """Returns `(gerrit_url, username, token)` for the Gerrit instance given by @cli_args.

    Credentials are resolved via the shared mechanism (environment, ~/.netrc, keyring,
    interactive prompt) - see `credentials_utils.credentials.resolve_credentials`.
    """
    username, password = resolve_credentials(
        service="Gerrit",
        url=cli_args.gerrit_url,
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
    parser.add_argument("--cache-mode", type=str, default="auto", choices=get_args(CacheMode))
    return parser


@asynccontextmanager
async def connected_gerrit_client(cli_args: Args, status: Status) -> AsyncIterator[GerritClient]:
    """A client of the Gerrit instance given by @cli_args, with the credentials it gives"""
    gerrit_url, username, password = select_credentials(cli_args)

    # astrein: disable=logging-named-placeholder
    _log().debug("authenticate on %s using username=%s", gerrit_url, username)
    status.start()
    status.update(f"authenticate at {gerrit_url}..")
    async with GerritClient(gerrit_url, username, password) as gerrit_client:
        yield gerrit_client


def repo_from_cli_args(cli_args: Args, gerrit_client: GerritClient) -> RemoteGerritRepo:
    """The repo of the branch given by the arguments of apply_code_owner_cli_args()"""
    return RemoteGerritRepo(
        gerrit_client, cli_args.project_name, cli_args.branch, cache_mode=cli_args.cache_mode
    )


def with_gerrit_client() -> Callable[
    [Callable[..., Coroutine[object, object, _ReturnT]]],
    Callable[..., Coroutine[object, object, _ReturnT]],
]:
    """Provides an entrypoint function with a GerritClient instance"""

    def decorator(
        func: Callable[..., Coroutine[object, object, _ReturnT]],
    ) -> Callable[..., Coroutine[object, object, _ReturnT]]:
        func_params = set(inspect.signature(func).parameters)

        @wraps(func)
        async def _with_gerrit_client(cli_args: Args, status: Status, **kwargs: object) -> _ReturnT:
            async with connected_gerrit_client(cli_args, status) as gerrit_client:
                available = {
                    "cli_args": cli_args,
                    "status": status,
                    "gerrit_client": gerrit_client,
                    **kwargs,
                }
                # astrein: disable=logging-named-placeholder
                _log().debug("call %s", func.__name__)
                status.stop()
                return await func(**{k: v for k, v in available.items() if k in func_params})

        return _with_gerrit_client

    return decorator


async def _demo_fetch_open_reviews() -> None:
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


# astrein: disable=unused-private-name
async def _demo_show_code_owners_info() -> None:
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

    # asyncio.run(_demo_show_code_owners_info())
    asyncio.run(_demo_fetch_open_reviews())
