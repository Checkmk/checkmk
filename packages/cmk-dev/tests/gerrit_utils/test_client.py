#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
from collections.abc import Mapping, Sequence
from typing import cast, override

import pytest

from cwz.gerrit_utils.client import CodeOwnersClient, GerritClient

_COMPONENT_INFO = 'type = "Component"\ndescription = "some component"\nmembers_required = false\n'


class _InMemoryRepoGerritClient(GerritClient):
    """Serves fixed repository files instead of querying a Gerrit server"""

    def __init__(self, files: Mapping[str, str]) -> None:
        super().__init__("https://gerrit.invalid", "user", "password")
        self._files = files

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
    async def get[T](self, request: str, params: None | Mapping[str, None | str | int] = None) -> T:
        assert request.endswith("/code_owners.config_files/")
        return cast("T", [f"/{path}" for path in self._files if path.endswith("OWNERS")])


def _component_files(component_id: str) -> dict[str, str]:
    return {
        f"component_owners/{component_id}/OWNERS_DEFINITION": f"{component_id}@example.com\n",
        f"component_owners/{component_id}/component_info.toml": _COMPONENT_INFO,
    }


_UNLIKE_GERRIT = pytest.mark.xfail(
    strict=True, reason="per-file patterns are not handled like Gerrit does"
)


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
    entries = owners_client._cached.entries[""]  # noqa: SLF001
    assert set(entries) == {"", "x.py"}
    assert entries[""].noparent and entries[""].components == {"root"}
    assert entries["x.py"].noparent and entries["x.py"].components == {"root"}


@pytest.mark.parametrize(
    ("path", "component"),
    [
        pytest.param(
            "pkg/cmk/engine/inventory.py",
            "inventory",
            id="path-from-owners-dir",
            marks=_UNLIKE_GERRIT,
        ),
        pytest.param(
            "pkg/x/cmk/engine/inventory.py", "inventory", id="path-in-subdir", marks=_UNLIKE_GERRIT
        ),
        pytest.param("pkg/inventory.py", "directory", id="path-needs-its-dirs"),
        pytest.param("pkg/cmk/engine/other.py", "directory", id="path-other-file"),
        pytest.param("pkg/README.md", "docs", id="glob-in-owners-dir"),
        pytest.param("pkg/a/b/README.md", "docs", id="glob-in-subdir"),
        pytest.param("pkg/cmk/engine/x.cfg", "config", id="dir-glob", marks=_UNLIKE_GERRIT),
        pytest.param("pkg/cmk/engine/sub/x.cfg", "directory", id="star-stops-at-slash"),
        pytest.param(
            "pkg/generated/a/b.py", "generated", id="globstar-in-owners-dir", marks=_UNLIKE_GERRIT
        ),
        pytest.param(
            "pkg/x/generated/a.py", "generated", id="globstar-in-subdir", marks=_UNLIKE_GERRIT
        ),
        pytest.param(
            "pkg/deep.py", "deep", id="leading-globstar-matches-no-dir", marks=_UNLIKE_GERRIT
        ),
        pytest.param(
            "pkg/a/b/deep.py", "deep", id="leading-globstar-matches-dirs", marks=_UNLIKE_GERRIT
        ),
        pytest.param("pkg/second.txt", "listed", id="list-in-owners-dir", marks=_UNLIKE_GERRIT),
        pytest.param("pkg/a/first.txt", "listed", id="list-in-subdir", marks=_UNLIKE_GERRIT),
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


@_UNLIKE_GERRIT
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


@_UNLIKE_GERRIT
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


@pytest.mark.xfail(strict=True, reason="the previous line's component takes over")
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
