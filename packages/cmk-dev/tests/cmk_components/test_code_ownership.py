#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

import pytest

from cmk_components.code_ownership import CodeOwnership, _matches_per_file_pattern

_COMPONENT_INFO = 'type = "Component"\ndescription = "some component"\nmembers_required = false\n'


class _InMemoryRepo:
    """Serves fixed repository files"""

    def __init__(self, files: Mapping[str, str]) -> None:
        self._files = files

    async def list_files(self) -> Sequence[PurePosixPath]:
        return [PurePosixPath(path) for path in self._files]

    async def file_content(self, file_path: PurePosixPath) -> str:
        try:
            return self._files[str(file_path)]
        except KeyError:
            raise FileNotFoundError(file_path) from None


def _component_files(component_id: str) -> dict[str, str]:
    return {
        f"component_owners/{component_id}/OWNERS_DEFINITION": f"{component_id}@example.com\n",
        f"component_owners/{component_id}/component_info.toml": _COMPONENT_INFO,
    }


def _ownership(files: Mapping[str, str]) -> CodeOwnership:
    return CodeOwnership(_InMemoryRepo(files))


def test_owners_lines_are_parsed_or_reported() -> None:
    """Every supported line shape is recorded, everything else is reported"""
    ownership = _ownership(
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

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "Invalid line in /OWNERS: 'per-file z.py'",
        "Invalid line in /OWNERS: 'include /some/OWNERS'",
        "Invalid line in /OWNERS: 'someone@example.com'",
    ]
    entries = ownership._entries[()]  # noqa: SLF001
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
    ownership = _ownership(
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

    assert asyncio.run(ownership.components_for_path(PurePosixPath(path))) == [component]


def test_per_file_glob_starting_with_slash_is_reported() -> None:
    """Gerrit matches globs against the path relative to the OWNERS file, so these never match"""
    ownership = _ownership(
        {
            **_component_files("root"),
            "OWNERS": "per-file a.py,/b.py=file:/component_owners/root/OWNERS_DEFINITION\n",
        }
    )

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == ["/OWNERS: `per-file` glob starting with `/` never matches: /b.py"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("a.py"))) == ["root"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("b.py"))) == []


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
    ownership = _ownership(
        {
            **_component_files("root"),
            "OWNERS": "per-file a.py,[b.py=file:/component_owners/root/OWNERS_DEFINITION\n",
        }
    )

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == ["/OWNERS: invalid `per-file` glob never matches: [b.py"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("a.py"))) == ["root"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("[b.py"))) == []


def test_per_file_pattern_with_empty_glob_is_invalid() -> None:
    """Gerrit rejects such lines, and the empty glob must not match every path"""
    lines = [
        "per-file =file:/component_owners/other/OWNERS_DEFINITION",
        "per-file a.py,=file:/component_owners/other/OWNERS_DEFINITION",
        "per-file a.py,,b.py=file:/component_owners/other/OWNERS_DEFINITION",
    ]
    ownership = _ownership(
        {
            **_component_files("root"),
            **_component_files("other"),
            "OWNERS": "".join(
                f"{line}\n" for line in ["file:/component_owners/root/OWNERS_DEFINITION", *lines]
            ),
        }
    )

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [f"Invalid line in /OWNERS: {line!r}" for line in lines]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("a.py"))) == ["root"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("c.py"))) == ["root"]


def test_owners_lines_allow_whitespace_like_gerrit() -> None:
    """Gerrit ignores whitespace around separators, but not within a glob"""
    ownership = _ownership(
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

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "Invalid line in /OWNERS: 'per-file e f.py=file:/component_owners/listed/OWNERS_DEFINITION'"
    ]
    entries = ownership._entries[()]  # noqa: SLF001
    assert set(entries) == {"", "a.py,b.py", "c.py,d.py"}
    assert entries[""].noparent and entries[""].components == {"root"}
    assert entries["c.py,d.py"].noparent
    assert asyncio.run(ownership.components_for_path(PurePosixPath("b.py"))) == ["listed"]


def test_missing_definition_file_is_reported_and_not_attributed() -> None:
    """A `file:` line with a missing definition is reported and ignored"""
    ownership = _ownership(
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

    issues = list(asyncio.run(ownership._ensure_all_entries_loaded()))  # noqa: SLF001

    assert issues == [
        "/noparent/OWNERS: file not found: file:/component_owners/missing/OWNERS_DEFINITION",
        "/sub/OWNERS: file not found: file:/component_owners/missing/OWNERS_DEFINITION",
    ]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("sub/x.py"))) == ["other"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("sub/y.py"))) == ["root"]
    assert asyncio.run(ownership.components_for_path(PurePosixPath("noparent/y.py"))) == []


def test_co_owned_path_lists_all_components() -> None:
    """Every component referenced by the governing OWNERS entry owns the path, sorted by id"""
    ownership = _ownership(
        {
            **_component_files("b"),
            **_component_files("a"),
            "OWNERS": (
                "file:/component_owners/b/OWNERS_DEFINITION\n"
                "file:/component_owners/a/OWNERS_DEFINITION\n"
            ),
        }
    )

    assert asyncio.run(ownership.components_for_path(PurePosixPath("x.py"))) == ["a", "b"]


def test_only_files_named_owners_apply_to_their_directory() -> None:
    """Like in Gerrit, files with a prefix or suffix take effect only when imported"""
    ownership = _ownership(
        {
            **_component_files("root"),
            "OWNERS": "file:/component_owners/root/OWNERS_DEFINITION\n",
            "sub/OWNERS": "",
            "sub/foo_OWNERS": "",
            "sub/OWNERS_BUILD": "",
        }
    )

    assert asyncio.run(ownership.owners_files()) == [
        PurePosixPath("OWNERS"),
        PurePosixPath("sub/OWNERS"),
    ]


def test_results_show_paths_absolute() -> None:
    """Paths are relative internally, but results show them like Gerrit, the root as empty string"""
    ownership = _ownership(
        {
            **_component_files("root"),
            **_component_files("sub"),
            "OWNERS": (
                "file:/component_owners/root/OWNERS_DEFINITION\n"
                "per-file *.md=file:/component_owners/root/OWNERS_DEFINITION\n"
            ),
            "sub/OWNERS": "file:/component_owners/sub/OWNERS_DEFINITION\n",
        }
    )

    components = asyncio.run(ownership.all_components_info(with_code_locations=True))

    assert {component_id: c.code_location for component_id, c in components.items()} == {
        "root": ["", "/*.md"],
        "sub": ["/sub"],
    }
    assert ownership._query(PurePosixPath("sub/x.py"))[0] == "/sub:"  # noqa: SLF001
    assert ownership._query(PurePosixPath("x.md"))[0] == ":*.md"  # noqa: SLF001


def test_component_without_info_file_gets_defaults() -> None:
    """A component with only its OWNERS_DEFINITION (CMK-40102 added one) still has its owners"""
    files = _component_files("new")
    del files["component_owners/new/component_info.toml"]
    components = asyncio.run(_ownership(files).all_components_info())

    assert (components["new"].component_owner_email, components["new"].type) == (
        "new@example.com",
        "Component",
    )
