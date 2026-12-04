#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import asyncio
import subprocess
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

import pytest

from cmk_components.code_ownership import CodeOwnership, LocalRepo

_COMPONENT_INFO = 'type = "Component"\ndescription = "some component"\nmembers_required = false\n'


def _component_files(component_id: str) -> dict[str, str]:
    return {
        f"component_owners/{component_id}/OWNERS_DEFINITION": f"{component_id}@example.com\n",
        f"component_owners/{component_id}/component_info.toml": _COMPONENT_INFO,
    }


def _write_repo(root: Path, files: Mapping[str, str]) -> None:
    for path, content in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(content)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)  # noqa: S603, S607 - test fixture setup


@pytest.fixture(name="repo_root")
def _repo_root(tmp_path: Path) -> Path:
    _write_repo(
        tmp_path,
        {
            **_component_files("root"),
            **_component_files("engine"),
            **_component_files("docs"),
            "OWNERS": "set noparent\nfile:/component_owners/root/OWNERS_DEFINITION\n",
            "engine/OWNERS": (
                "set noparent\n"
                "file:/component_owners/engine/OWNERS_DEFINITION\n"
                "per-file *.md=file:/component_owners/docs/OWNERS_DEFINITION\n"
                "per-file gone.py=file:/component_owners/gone/OWNERS_DEFINITION\n"
            ),
            "engine/core.py": "",
        },
    )
    # like the `bazel-*` symlinks in a Checkmk checkout
    (tmp_path / "bazel-out").symlink_to(tmp_path / "engine", target_is_directory=True)
    _git(tmp_path, "init")
    return tmp_path


@pytest.mark.parametrize(
    ("path", "component"),
    [
        pytest.param("setup.py", "root", id="root-directory"),
        pytest.param("engine/core.py", "engine", id="owners-directory"),
        pytest.param("engine/sub/new.py", "engine", id="nonexistent-path"),
        pytest.param("engine/README.md", "docs", id="per-file"),
        pytest.param("engine/gone.py", "engine", id="missing-definition-ignored"),
    ],
)
def test_ownership_from_files_on_disk(repo_root: Path, path: str, component: str) -> None:
    """Paths resolve like on Gerrit, with the files read from disk"""
    ownership = CodeOwnership(LocalRepo(repo_root))

    assert asyncio.run(ownership.components_for_path(PurePosixPath(path))) == [component]


def test_components_and_code_locations_from_files_on_disk(repo_root: Path) -> None:
    """Every defined component is found, with the OWNERS entries referencing it"""
    ownership = CodeOwnership(LocalRepo(repo_root))

    components = asyncio.run(ownership.all_components_info(with_code_locations=True))

    assert {component_id: c.code_location for component_id, c in components.items()} == {
        "docs": ["/engine/*.md"],
        "engine": ["/engine"],
        "root": [""],
    }


def test_directory_symlinks_are_left_out(repo_root: Path) -> None:
    """git lists a symlink like a file, also one to a directory like the `bazel-*` symlinks"""
    assert PurePosixPath("bazel-out") not in asyncio.run(LocalRepo(repo_root).list_files())


def test_ignored_files_are_left_out(repo_root: Path) -> None:
    """Such as the OWNERS files of dependencies in `node_modules`"""
    _write_repo(repo_root, {".gitignore": "/ignored/\n", "ignored/OWNERS": ""})

    assert PurePosixPath("ignored/OWNERS") not in asyncio.run(LocalRepo(repo_root).list_files())


def test_deleted_files_are_left_out(repo_root: Path) -> None:
    """git still lists a deleted file until the deletion is staged"""
    _git(repo_root, "add", "engine/OWNERS")
    (repo_root / "engine/OWNERS").unlink()

    assert PurePosixPath("engine/OWNERS") not in asyncio.run(LocalRepo(repo_root).list_files())


def test_files_of_nested_repositories_are_left_out(repo_root: Path) -> None:
    """Like those of submodules, they belong to another repository"""
    _write_repo(repo_root, {"nested/OWNERS": ""})
    _git(repo_root / "nested", "init")

    assert not any(
        path.is_relative_to("nested") for path in asyncio.run(LocalRepo(repo_root).list_files())
    )


def test_subdirectory_of_the_checkout_is_refused(repo_root: Path) -> None:
    """git would list paths relative to it, OWNERS files reference them relative to the toplevel"""
    with pytest.raises(ValueError, match="Not the toplevel"):
        LocalRepo(repo_root / "engine")


@pytest.mark.parametrize("file_path", ["../secret", "sub/../../secret"])
def test_relative_path_outside_the_checkout_is_not_found(tmp_path: Path, file_path: str) -> None:
    """A path from an OWNERS file must not read anything outside the checkout"""
    (root := tmp_path / "repo" / "sub").mkdir(parents=True)
    (tmp_path / "secret").write_text("")
    _git(root.parent, "init")

    with pytest.raises(FileNotFoundError):
        asyncio.run(LocalRepo(root.parent).file_content(PurePosixPath(file_path)))


def test_relative_path_staying_in_the_checkout_is_read(tmp_path: Path) -> None:
    """`..` is fine as long as the path does not leave the checkout"""
    (tmp_path / "sub").mkdir()
    (tmp_path / "file").write_text("content")
    _git(tmp_path, "init")

    assert asyncio.run(LocalRepo(tmp_path).file_content(PurePosixPath("sub/../file"))) == "content"


def test_absolute_path_is_not_found(tmp_path: Path) -> None:
    """Paths are relative to the checkout, an absolute one would leave it"""
    (root := tmp_path / "repo").mkdir()
    (secret := tmp_path / "secret").write_text("")
    _git(root, "init")

    with pytest.raises(FileNotFoundError):
        asyncio.run(LocalRepo(root).file_content(PurePosixPath(secret)))
