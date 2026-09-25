#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import cast, override

import pytest

from cwz.gerrit_utils.client import (
    CodeOwnersClient,
    GerritClient,
    Params,
    RemoteGerritRepo,
    _matches_per_file_pattern,
)

_COMPONENT_INFO = 'type = "Component"\ndescription = "some component"\nmembers_required = false\n'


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
        return [f"/{path}" for path in self._files]

    @override
    async def get[T](self, request: str, params: None | Params = None) -> T:
        assert request.endswith("/code_owners.config_files/")
        return cast("T", [f"/{path}" for path in self._files if path.endswith("OWNERS")])


def _component_files(component_id: str) -> dict[str, str]:
    return {
        f"component_owners/{component_id}/OWNERS_DEFINITION": f"{component_id}@example.com\n",
        f"component_owners/{component_id}/component_info.toml": _COMPONENT_INFO,
    }


def _owners_client(files: Mapping[str, str]) -> CodeOwnersClient:
    return CodeOwnersClient(_InMemoryRepoGerritClient(files), "project", "branch")


def test_owners_lines_are_parsed_or_reported() -> None:
    """Every supported line shape is recorded, everything else is reported"""
    owners_client = _owners_client(
        {
            **_component_files("root"),
            "OWNERS": (
                "set noparent  # trailing comment\n"
                "file:/component_owners/root/OWNERS_DEFINITION\n"
                "\n"
                "# full-line comment\n"
                "per-file x.py=set noparent\n"
                "per-file x.py=file:/component_owners/root/OWNERS_DEFINITION\n"
                "per-file z.py\n"
                "include /some/OWNERS\n"
                "someone@example.com\n"
            ),
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "Invalid line in /OWNERS: 'per-file z.py'",
        "Invalid line in /OWNERS: 'include /some/OWNERS'",
        "Invalid line in /OWNERS: 'someone@example.com'",
    ]
    entries = owners_client._entries[""]  # noqa: SLF001
    assert set(entries) == {"", "x.py"}
    assert entries[""].noparent and entries[""].components == {"root"}
    assert entries["x.py"].noparent and entries["x.py"].components == {"root"}


@pytest.mark.parametrize(
    ("path", "component"),
    [
        pytest.param("pkg/cmk/engine/inventory.py", "inventory", id="path-from-owners-dir"),
        pytest.param("pkg/x/cmk/engine/inventory.py", "inventory", id="path-in-subdir"),
        pytest.param("pkg/inventory.py", "directory", id="path-needs-its-dirs"),
        pytest.param("pkg/cmk/engine/other.py", "directory", id="path-other-file"),
        pytest.param("pkg/README.md", "docs", id="glob-in-owners-dir"),
        pytest.param("pkg/a/b/README.md", "docs", id="glob-in-subdir"),
        pytest.param("pkg/cmk/engine/x.cfg", "config", id="dir-glob"),
        pytest.param("pkg/cmk/engine/sub/x.cfg", "directory", id="star-stops-at-slash"),
        pytest.param("pkg/generated/a/b.py", "generated", id="globstar-in-owners-dir"),
        pytest.param("pkg/x/generated/a.py", "generated", id="globstar-in-subdir"),
        pytest.param("pkg/deep.py", "directory", id="leading-globstar-needs-a-dir"),
        pytest.param("pkg/a/b/deep.py", "deep", id="leading-globstar-matches-dirs"),
        pytest.param("pkg/second.txt", "listed", id="list-in-owners-dir"),
        pytest.param("pkg/a/first.txt", "listed", id="list-in-subdir"),
        pytest.param("pkg/abs.py", "directory", id="absolute-never-matches"),
    ],
)
def test_per_file_patterns_match_like_gerrit(path: str, component: str) -> None:
    """Patterns match the path relative to the OWNERS file, in any subdirectory"""
    owners_client = _owners_client(
        {
            **_component_files("directory"),
            **_component_files("inventory"),
            **_component_files("docs"),
            **_component_files("config"),
            **_component_files("generated"),
            **_component_files("deep"),
            **_component_files("listed"),
            **_component_files("absolute"),
            "pkg/OWNERS": (
                "file:/component_owners/directory/OWNERS_DEFINITION\n"
                "per-file cmk/engine/inventory.py=file:/component_owners/inventory/OWNERS_DEFINITION\n"
                "per-file *.md=file:/component_owners/docs/OWNERS_DEFINITION\n"
                "per-file engine/*.cfg=file:/component_owners/config/OWNERS_DEFINITION\n"
                "per-file generated/**=file:/component_owners/generated/OWNERS_DEFINITION\n"
                "per-file **/deep.py=file:/component_owners/deep/OWNERS_DEFINITION\n"
                "per-file first.txt,second.txt=file:/component_owners/listed/OWNERS_DEFINITION\n"
                "per-file /abs.py=file:/component_owners/absolute/OWNERS_DEFINITION\n"
            ),
        }
    )

    assert asyncio.run(owners_client.component_for_path(path)) == component


def test_per_file_glob_starting_with_slash_is_reported() -> None:
    """Gerrit matches globs against the path relative to the OWNERS file, so these never match"""
    owners_client = _owners_client(
        {
            **_component_files("root"),
            "OWNERS": "per-file a.py,/b.py=file:/component_owners/root/OWNERS_DEFINITION\n",
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == ["/OWNERS: `per-file` glob starting with `/` never matches: /b.py"]
    assert asyncio.run(owners_client.component_for_path("a.py")) == "root"
    assert asyncio.run(owners_client.component_for_path("b.py")) is None


@pytest.mark.parametrize(
    ("path", "glob", "matches"),
    [
        pytest.param("a/b/c.py", "a/**/c.py", True, id="globstar-between-dirs"),
        pytest.param("a/c.py", "a/**/c.py", False, id="globstar-needs-both-slashes"),
        pytest.param("a/b.py", "a**.py", True, id="globstar-within-name"),
        pytest.param("a/b.py", "a?b.py", False, id="question-mark-not-slash"),
        pytest.param("b.py", "[ab].py", True, id="class"),
        pytest.param("c.py", "[!ab].py", True, id="negated-class"),
        pytest.param("a/b.py", "a[!b]b.py", False, id="negated-class-not-slash"),
        pytest.param("^.py", "[^].py", True, id="caret-in-class-is-literal"),
        pytest.param("x.py", "{x}.py", True, id="group"),
        pytest.param("*.py", r"\*.py", True, id="escape"),
        pytest.param("a.py", r"\*.py", False, id="escaped-star-is-literal"),
        pytest.param("x.py", "{x.py", False, id="unclosed-group"),
        pytest.param("x.py", "[x.py", False, id="unclosed-class"),
        pytest.param("b.py", "[b-a].py", False, id="reversed-range"),
        pytest.param("a.py", "a.py\\", False, id="trailing-escape"),
    ],
)
def test_per_file_globs_have_java_nio_syntax(path: str, glob: str, *, matches: bool) -> None:
    """Gerrit matches globs with Java NIO's PathMatcher"""
    assert _matches_per_file_pattern(PurePosixPath(path), glob) is matches


def test_invalid_per_file_glob_is_reported() -> None:
    """Gerrit never matches a glob that Java NIO rejects"""
    owners_client = _owners_client(
        {
            **_component_files("root"),
            "OWNERS": "per-file a.py,[b.py=file:/component_owners/root/OWNERS_DEFINITION\n",
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == ["/OWNERS: invalid `per-file` glob never matches: [b.py"]
    assert asyncio.run(owners_client.component_for_path("a.py")) == "root"
    assert asyncio.run(owners_client.component_for_path("[b.py")) is None


def test_per_file_pattern_with_empty_glob_is_invalid() -> None:
    """Gerrit rejects such lines, and the empty glob must not match every path"""
    lines = [
        "per-file =file:/component_owners/other/OWNERS_DEFINITION",
        "per-file a.py,=file:/component_owners/other/OWNERS_DEFINITION",
        "per-file a.py,,b.py=file:/component_owners/other/OWNERS_DEFINITION",
    ]
    owners_client = _owners_client(
        {
            **_component_files("root"),
            **_component_files("other"),
            "OWNERS": "".join(
                f"{line}\n" for line in ["file:/component_owners/root/OWNERS_DEFINITION", *lines]
            ),
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [f"Invalid line in /OWNERS: {line!r}" for line in lines]
    assert asyncio.run(owners_client.component_for_path("a.py")) == "root"
    assert asyncio.run(owners_client.component_for_path("c.py")) == "root"


def test_owners_lines_allow_whitespace_like_gerrit() -> None:
    """Gerrit ignores whitespace around separators, but not within a glob"""
    owners_client = _owners_client(
        {
            **_component_files("root"),
            **_component_files("listed"),
            "OWNERS": (
                "file: /component_owners/root/OWNERS_DEFINITION\n"
                "set  noparent\n"
                "per-file\ta.py , b.py = file:/component_owners/listed/OWNERS_DEFINITION\n"
                "per-file c.py,d.py=set\tnoparent\n"
                "per-file e f.py=file:/component_owners/listed/OWNERS_DEFINITION\n"
            ),
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "Invalid line in /OWNERS: 'per-file e f.py=file:/component_owners/listed/OWNERS_DEFINITION'"
    ]
    entries = owners_client._entries[""]  # noqa: SLF001
    assert set(entries) == {"", "a.py,b.py", "c.py,d.py"}
    assert entries[""].noparent and entries[""].components == {"root"}
    assert entries["c.py,d.py"].noparent
    assert asyncio.run(owners_client.component_for_path("b.py")) == "listed"


def test_missing_definition_file_is_reported_and_not_attributed() -> None:
    """A `file:` line with a missing definition is reported and ignored"""
    owners_client = _owners_client(
        {
            **_component_files("root"),
            **_component_files("other"),
            "OWNERS": "file:/component_owners/root/OWNERS_DEFINITION\n",
            "noparent/OWNERS": "set noparent\nfile:/component_owners/missing/OWNERS_DEFINITION\n",
            "sub/OWNERS": (
                "per-file x.py=file:/component_owners/other/OWNERS_DEFINITION\n"
                "file:/component_owners/missing/OWNERS_DEFINITION\n"
            ),
        }
    )

    issues = list(asyncio.run(owners_client._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "/noparent/OWNERS: file not found: file:/component_owners/missing/OWNERS_DEFINITION",
        "/sub/OWNERS: file not found: file:/component_owners/missing/OWNERS_DEFINITION",
    ]
    assert asyncio.run(owners_client.component_for_path("sub/x.py")) == "other"
    assert asyncio.run(owners_client.component_for_path("sub/y.py")) == "root"
    assert asyncio.run(owners_client.component_for_path("noparent/y.py")) is None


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
    asyncio.run(cached_repo.file_content("OWNERS"))
    cached_repo.persist_cache()

    repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "new", "sub/OWNERS": "new"}, commit=commit),
        "project",
        "branch",
        cache_dir=tmp_path,
    )
    asyncio.run(repo.load_cache(mode))

    expected_files, expected_content = {
        "cache": (["/OWNERS"], "cached"),
        "gerrit": (["/OWNERS", "/sub/OWNERS"], "new"),
    }[expected_source]
    assert asyncio.run(repo.list_files()) == expected_files
    assert asyncio.run(repo.list_owners_files()) == expected_files
    assert asyncio.run(repo.file_content("/OWNERS")) == expected_content


def _write_cache(cache_dir: Path) -> None:
    """Writes the cache file of project and branch, holding the content "cached" for OWNERS"""
    repo = RemoteGerritRepo(
        _InMemoryRepoGerritClient({"OWNERS": "cached"}), "project", "branch", cache_dir=cache_dir
    )
    asyncio.run(repo.load_cache("auto"))
    asyncio.run(repo.file_content("OWNERS"))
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
    assert asyncio.run(repo.file_content("OWNERS")) == "cached"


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
    assert asyncio.run(other.file_content("OWNERS")) == "new"
    other.persist_cache()

    repo = _repo_on_gerrit_content(tmp_path)
    asyncio.run(repo.load_cache("auto"))
    assert asyncio.run(repo.file_content("OWNERS")) == "cached"
