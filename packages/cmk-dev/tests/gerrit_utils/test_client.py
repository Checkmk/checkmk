#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import cast, override

import pytest

from cwz.gerrit_utils.client import GerritClient, Params, RemoteGerritRepo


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
    async def repo_file_content(self, file_path: str, project: str, branch: str) -> str:
        try:
            return self._files[file_path.lstrip("/")]
        except KeyError:
            raise FileNotFoundError(file_path) from None

    @override
    async def list_files(self, project: str, branch: str) -> Sequence[str]:
        return list(self._files)

    @override
    async def get[T](self, request: str, params: None | Params = None) -> T:
        assert request.endswith("/code_owners.config_files/")
        return cast("T", [f"/{path}" for path in self._files if path.endswith("OWNERS")])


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
    tmp_path: Path, mode: str, commit: str, expected_source: str
) -> None:
    """What has been read is served from the cache file, depending on @mode and the branch tip"""
    cached_repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "cached"}, commit="cached-commit"),
        "project",
        "branch",
        cache_dir=tmp_path,
    )
    asyncio.run(cached_repo.load_cache("auto"))
    asyncio.run(cached_repo.list_files())
    asyncio.run(cached_repo.list_owners_files())
    asyncio.run(cached_repo.file_content(PurePosixPath("OWNERS")))
    cached_repo.persist_cache()

    repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "new", "sub/OWNERS": "new"}, commit=commit),
        "project",
        "branch",
        cache_dir=tmp_path,
    )
    asyncio.run(repo.load_cache(mode))

    expected_files, expected_content = {
        "cache": (["OWNERS"], "cached"),
        "gerrit": (["OWNERS", "sub/OWNERS"], "new"),
    }[expected_source]
    assert asyncio.run(repo.list_files()) == list(map(PurePosixPath, expected_files))
    assert asyncio.run(repo.list_owners_files()) == list(map(PurePosixPath, expected_files))
    assert asyncio.run(repo.file_content(PurePosixPath("OWNERS"))) == expected_content


def _write_cache(cache_dir: Path) -> None:
    """Writes the cache file of project and branch, holding the content "cached" for OWNERS"""
    repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "cached"}), "project", "branch", cache_dir=cache_dir
    )
    asyncio.run(repo.load_cache("auto"))
    asyncio.run(repo.file_content(PurePosixPath("OWNERS")))
    repo.persist_cache()


def _repo_on_gerrit_content(
    cache_dir: Path, project: str = "project", branch: str = "branch"
) -> RemoteGerritRepo:
    """A repository whose Gerrit serves the content "new" for OWNERS"""
    return RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "new"}), project, branch, cache_dir=cache_dir
    )


def test_cache_file_is_kept_if_never_loaded(tmp_path: Path) -> None:
    """A run that ends before load_cache() leaves the cache file alone"""
    _write_cache(tmp_path)
    _repo_on_gerrit_content(tmp_path).persist_cache()

    repo = _repo_on_gerrit_content(tmp_path)
    asyncio.run(repo.load_cache("auto"))
    assert asyncio.run(repo.file_content(PurePosixPath("OWNERS"))) == "cached"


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
    other = _repo_on_gerrit_content(tmp_path, project, branch)
    asyncio.run(other.load_cache("always"))
    assert asyncio.run(other.file_content(PurePosixPath("OWNERS"))) == "new"
    other.persist_cache()

    repo = _repo_on_gerrit_content(tmp_path)
    asyncio.run(repo.load_cache("auto"))
    assert asyncio.run(repo.file_content(PurePosixPath("OWNERS"))) == "cached"
