#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping
from pathlib import Path

from git.repo import Repo

from cmk.utils.werks.mail import File, get_change, WerkAdded, WerkModified, WerkRemoved


def _init_repo(path: Path) -> Repo:
    repo = Repo.init(path)
    with repo.config_writer() as writer:
        writer.set_value("user", "email", "git@example.com")
        writer.set_value("user", "name", "git")
    return repo


def _commit(repo: Repo, files: Mapping[str, str]) -> None:
    root = Path(repo.working_dir)
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")
    repo.index.add(list(files))
    repo.index.commit("commit")


def test_added_werk_is_found(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})

    werk_commit = get_change(repo.head.commit)

    assert werk_commit is not None
    assert werk_commit.changes == [
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_removed_werk_is_found(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    repo.index.remove([".werks/1234.md"], working_tree=True)
    repo.index.commit("commit")

    werk_commit = get_change(repo.head.commit)

    assert werk_commit is not None
    assert werk_commit.changes == [
        WerkRemoved(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_changed_werk_is_found_with_its_diff(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    _commit(repo, {".werks/1234.md": "Other text.\n"})

    werk_commit = get_change(repo.head.commit)

    assert werk_commit is not None
    assert werk_commit.changes == [
        WerkModified(
            File(name="1234.md", path=".werks/1234.md", content="Other text.\n"),
            diff="- Some werk.\n+ Other text.\n  ",
        )
    ]


def test_renamed_werk_is_removed_and_added(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234": "Some werk.\n"})
    repo.index.move([".werks/1234", ".werks/1234.md"])
    repo.index.commit("commit")

    werk_commit = get_change(repo.head.commit)

    assert werk_commit is not None
    assert werk_commit.changes == [
        WerkRemoved(File(name="1234", path=".werks/1234", content="Some werk.\n")),
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n")),
    ]


def test_files_below_werks_that_are_no_werks_are_ignored(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/config": "Some config.\n"})

    assert get_change(repo.head.commit) is None


def test_werks_are_found_with_a_symlinked_gitmodules(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    # GitPython's diff loses everything on a symlinked .gitmodules, as in Bazel's execroot.
    (tmp_path / "gitmodules").touch()
    (tmp_path / "repo" / ".gitmodules").symlink_to(tmp_path / "gitmodules")

    werk_commit = get_change(repo.head.commit)

    assert werk_commit is not None
    assert werk_commit.changes == [
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]
