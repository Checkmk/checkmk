#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
from argparse import ArgumentParser
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import override

import pytest
from cmk_dev_lib.gerrit.client import (
    apply_code_owner_cli_args,
    CacheMode,
    GerritClient,
    RemoteGerritRepo,
    repo_from_cli_args,
)


class _InMemoryRepoGerritClient(GerritClient):
    """Serves fixed repository files instead of querying a Gerrit server"""

    def __init__(self, files: Mapping[str, str], commit: str = "commit") -> None:
        super().__init__("https://gerrit.invalid", "user", "password")
        self._files = files
        self._commit = commit

    @override
    async def commit_id(self, project: str, branch: str) -> str:
        return self._commit

    @override
    async def commit_file_content(self, file_path: str, project: str, commit: str) -> str:
        try:
            return self._files[file_path.lstrip("/")]
        except KeyError:
            raise FileNotFoundError(file_path) from None

    @override
    async def list_files(self, project: str, commit: str) -> Sequence[str]:
        return list(self._files)


class _UnreachableGerritClient(_InMemoryRepoGerritClient):
    """Fails to tell the branch tip"""

    def __init__(self) -> None:
        super().__init__({})

    @override
    async def commit_id(self, project: str, branch: str) -> str:
        raise ConnectionError


async def _files_and_owners(repo: RemoteGerritRepo) -> tuple[Sequence[PurePosixPath], str]:
    """The files of @repo and the content of its OWNERS file, read within ``async with``"""
    async with repo:
        return await repo.list_files(), await repo.file_content(PurePosixPath("OWNERS"))


@pytest.mark.parametrize(
    ("mode", "commit", "expected_source"),
    [
        pytest.param("auto", "cached-commit", "cache", id="auto-same-commit"),
        pytest.param("auto", "new-commit", "gerrit", id="auto-other-commit"),
        pytest.param("always", "new-commit", "cache", id="always"),
        pytest.param("never", "cached-commit", "gerrit", id="never"),
    ],
)
def test_cache_file_serves_files_of_its_commit(
    tmp_path: Path, mode: CacheMode, commit: str, expected_source: str
) -> None:
    """What has been read is served from the cache file, depending on @mode and the branch tip"""
    cached_repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "cached"}, commit="cached-commit"),
        "project",
        "branch",
        cache_mode="auto",
        cache_dir=tmp_path,
    )
    asyncio.run(_files_and_owners(cached_repo))

    repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "new", "sub/OWNERS": "new"}, commit=commit),
        "project",
        "branch",
        cache_mode=mode,
        cache_dir=tmp_path,
    )

    expected_files, expected_content = {
        "cache": (["OWNERS"], "cached"),
        "gerrit": (["OWNERS", "sub/OWNERS"], "new"),
    }[expected_source]
    assert asyncio.run(_files_and_owners(repo)) == (
        list(map(PurePosixPath, expected_files)),
        expected_content,
    )


def _write_cache(cache_dir: Path) -> None:
    """Writes the cache file of project and branch, holding the content "cached" for OWNERS"""
    asyncio.run(
        _files_and_owners(
            RemoteGerritRepo(
                _InMemoryRepoGerritClient({"OWNERS": "cached"}),
                "project",
                "branch",
                cache_mode="auto",
                cache_dir=cache_dir,
            )
        )
    )


def _repo_on_gerrit_content(
    cache_dir: Path,
    project: str = "project",
    branch: str = "branch",
    cache_mode: CacheMode = "auto",
) -> RemoteGerritRepo:
    """A repository whose Gerrit serves the content "new" for OWNERS"""
    return RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "new"}),
        project,
        branch,
        cache_mode=cache_mode,
        cache_dir=cache_dir,
    )


def test_cache_file_is_kept_if_entering_fails(tmp_path: Path) -> None:
    """A repository that could not read the branch tip leaves the cache file alone"""
    _write_cache(tmp_path)
    with pytest.raises(ConnectionError):
        asyncio.run(
            _files_and_owners(
                RemoteGerritRepo(
                    _UnreachableGerritClient(),
                    "project",
                    "branch",
                    cache_mode="auto",
                    cache_dir=tmp_path,
                )
            )
        )

    assert asyncio.run(_files_and_owners(_repo_on_gerrit_content(tmp_path)))[1] == "cached"


@pytest.mark.parametrize(
    ("project", "branch"),
    [
        pytest.param("other", "branch", id="other-project"),
        pytest.param("project", "other", id="other-branch"),
        pytest.param("project", "branch/x", id="branch-with-slash"),
    ],
)
def test_cache_file_belongs_to_project_and_branch(
    tmp_path: Path, project: str, branch: str
) -> None:
    """Even @mode "always" neither serves nor overwrites the cache of another project or branch"""
    _write_cache(tmp_path)
    other = _repo_on_gerrit_content(tmp_path, project, branch, cache_mode="always")
    assert asyncio.run(_files_and_owners(other))[1] == "new"

    assert asyncio.run(_files_and_owners(_repo_on_gerrit_content(tmp_path)))[1] == "cached"


class _MovingBranchGerritClient(GerritClient):
    """A branch whose tip moves from commit "first" to "second" once it has been read. Every commit
    has one file, named after the commit, whose content is the commit."""

    def __init__(self) -> None:
        super().__init__("https://gerrit.invalid", "user", "password")
        self._tip = "first"

    @override
    async def commit_id(self, project: str, branch: str) -> str:
        tip, self._tip = self._tip, "second"
        return tip

    @override
    async def commit_file_content(self, file_path: str, project: str, commit: str) -> str:
        return commit

    @override
    async def list_files(self, project: str, commit: str) -> Sequence[str]:
        return [commit]


def test_files_are_read_at_the_entered_commit(tmp_path: Path) -> None:
    """A branch moving on after entry changes nothing about what is read"""
    repo = RemoteGerritRepo(
        _MovingBranchGerritClient(), "project", "branch", cache_mode="never", cache_dir=tmp_path
    )
    assert asyncio.run(_files_and_owners(repo)) == ([PurePosixPath("first")], "first")


def test_repo_from_cli_args_reads_the_code_owner_cli_args() -> None:
    """Every argument repo_from_cli_args() reads is defined by apply_code_owner_cli_args()"""
    cli_args = apply_code_owner_cli_args(ArgumentParser()).parse_args([])
    repo_from_cli_args(cli_args, _InMemoryRepoGerritClient({}))
