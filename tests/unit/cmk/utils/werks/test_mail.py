#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping
from pathlib import Path

import pytest
from git.objects.commit import Commit
from git.repo import Repo

from cmk.utils.werks.mail import (
    Args,
    File,
    get_changes,
    get_werk_commits,
    WerkAdded,
    WerkModified,
    WerkRemoved,
)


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


def _args(repo_path: Path, assume_no_notes_but: str = "") -> Args:
    return Args(
        repo_path=repo_path,
        branch="HEAD",
        ref="werk_mail",
        ref_fixup="werk_mail_fixup",
        mail="",
        assume_no_notes_but=assume_no_notes_but,
        do_send_mail=False,
        do_fetch_git_notes=False,
        do_push_git_notes=False,
        do_add_notes=False,
    )


def test_added_werk_is_found(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})

    [werk_commit] = get_changes([repo.head.commit])

    assert werk_commit.changes == [
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_removed_werk_is_found(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    repo.index.remove([".werks/1234.md"], working_tree=True)
    repo.index.commit("commit")

    [werk_commit] = get_changes([repo.head.commit])

    assert werk_commit.changes == [
        WerkRemoved(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_changed_werk_is_found_with_its_diff(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    _commit(repo, {".werks/1234.md": "Other text.\n"})

    [werk_commit] = get_changes([repo.head.commit])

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

    [werk_commit] = get_changes([repo.head.commit])

    assert werk_commit.changes == [
        WerkRemoved(File(name="1234", path=".werks/1234", content="Some werk.\n")),
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n")),
    ]


def test_files_below_werks_that_are_no_werks_are_ignored(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/config": "Some config.\n"})

    assert get_changes([repo.head.commit]) == []


def test_werks_are_found_with_a_symlinked_gitmodules(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    # GitPython's diff loses everything on a symlinked .gitmodules, as in Bazel's execroot.
    (tmp_path / "gitmodules").touch()
    (tmp_path / "repo" / ".gitmodules").symlink_to(tmp_path / "gitmodules")

    [werk_commit] = get_changes([repo.head.commit])

    assert werk_commit.changes == [
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_werk_changes_stay_with_their_commits(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    _commit(repo, {"README": "Other text.\n"})
    _commit(repo, {".werks/1235.md": "Other werk.\n"})
    newest, other, oldest = list(repo.iter_commits())[:3]

    werk_commits = get_changes([newest, other, oldest])

    assert [(wc.commit, [change.file.name for change in wc.changes]) for wc in werk_commits] == [
        (newest, ["1235.md"]),
        (oldest, ["1234.md"]),
    ]


def test_merge_is_diffed_against_its_first_parent(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    main = repo.active_branch
    repo.create_head("side").checkout()
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    main.checkout()
    _commit(repo, {"README": "Other text.\n"})
    repo.git.merge("--no-ff", "-m", "merge", "side")

    [werk_commit] = get_changes([repo.head.commit])

    assert werk_commit.changes == [
        WerkAdded(File(name="1234.md", path=".werks/1234.md", content="Some werk.\n"))
    ]


def test_werk_commits_after_the_last_noted_commit_are_found(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    repo.git.notes("--ref=werk_mail", "add", "-m", "mailed")
    _commit(repo, {".werks/1235.md": "Other werk.\n"})
    _commit(repo, {".werks/1236.md": "Third werk.\n"})
    newest, older = list(repo.iter_commits())[:2]

    werk_commits = get_werk_commits(repo, "HEAD", _args(tmp_path))

    assert [wc.commit for wc in werk_commits] == [older, newest]


def test_noted_head_has_no_werk_commits_after_it(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    repo.git.notes("--ref=werk_mail", "add", "-m", "mailed")

    assert get_werk_commits(repo, "HEAD", _args(tmp_path)) == []


def test_werk_commits_after_the_assumed_commit_are_found_despite_notes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    _commit(repo, {".werks/1235.md": "Other werk.\n"})
    repo.git.notes("--ref=werk_mail", "add", "-m", "mailed")
    _commit(repo, {".werks/1236.md": "Third werk.\n"})
    newest, noted, assumed = list(repo.iter_commits())[:3]

    werk_commits = get_werk_commits(repo, "HEAD", _args(tmp_path, assumed.hexsha))

    assert [wc.commit for wc in werk_commits] == [noted, newest]


def test_commit_given_twice_has_its_werk_changes_once(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {"README": "Some text.\n"})
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    commit = repo.head.commit

    werk_commits = get_changes([commit, commit])

    assert [[change.file.name for change in wc.changes] for wc in werk_commits] == [
        ["1234.md"],
        ["1234.md"],
    ]


def test_commit_git_cannot_read_is_an_error(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit(repo, {".werks/1234.md": "Some werk.\n"})
    unknown = Commit(repo, bytes.fromhex("12" * 20), parents=(repo.head.commit,))

    with pytest.raises(RuntimeError, match=unknown.hexsha):
        get_changes([unknown])
