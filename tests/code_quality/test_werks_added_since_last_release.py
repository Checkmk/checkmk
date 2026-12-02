#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Werks added since the last release must not have a version.

Werks are created without a version. After a final release, the burn-werks job
writes the released version into every Werk without one, see
https://devdocs.lan.checkmk.net/devdoc/arch-werk.html#burn-the-werks. So every
Werk with a version is in the tree of the last release tag of its branch. The
test reads only this tree, no git history.

The last release of a version branch is its newest release up to VERSION. The
last release of master is the first release of the newest version branch, as
only the burn commit of this release reaches master. A version branch without a
release yet has the last release of master.

On 2.5.0:
                                         v2.5.0p4
                                            |
    release/2.5.0p4                o--------T--------B
                                  /
    2.5.0       ---1-------------o----2--------------------B'---3--  VERSION 2.5.0p5

On master:
                              v2.5.0b1
                                 |
    release/2.5.0b1        o-----T-----B
                          /
    2.5.0           o----o
                   /
    master   --1--o----2---------------B'---3--  VERSION 3.0.0b1

    T   last release tag
    B   burn commit on top of T, writes the released version into Werk 1
    B'  B, cherry-picked; it does not have to be an ancestor of HEAD
    1   in T, so it may have a version
    2   added after the branch of T was cut, 3 added after B': both are not in
        T, so they must not have a version

Conversely, a released Werk must keep its version: without one, the next burn
writes a later version into it. As the burn commit of the newest release may
still be in review, the test reads the release before it. Only releases of the
base of VERSION count, so master is not checked: there, the Werks of v2.5.0b1
got their versions before Werks were created without one.
"""

import re
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import NamedTuple

import git
import pytest

from cmk.ccc.version import __version__, Version
from cmk.werks import load_werk
from cmk.werks.utils import load_raw_files
from tests.testlib.common.repo import repo_path

FINAL_RELEASE_TAG_RE = re.compile(r"v(\d+\.\d+\.\d+(?:[bip]\d+)?)(?:\+security)?")
WERK_FILE_NAME_RE = re.compile(r"(\d+)(?:\.md)?")

HALL_OF_SHAME: set[int] = {
    16948,  # the fix shipped with 2.5.0p16, its Werk was added after 2.5.0p23
}

BURN_THE_WERKS = (
    "Werks are created without a version. After the release, the release script burns the "
    "released version into them, see "
    "https://devdocs.lan.checkmk.net/devdoc/arch-werk.html#burn-the-werks"
)


class Release(NamedTuple):
    version: Version
    tag: git.TagReference


def test_werks_added_since_last_release_have_no_version() -> None:
    current_version = Version.from_str(__version__)
    last_release = _last_release_tag(_git_repo(), current_version)

    werk_ids = _werk_ids_added_with_version(repo_path() / ".werks", last_release)

    assert not werk_ids, (
        f"Remove the version from these Werks: {', '.join(map(str, werk_ids))}\n\n"
        f"{BURN_THE_WERKS}\n\n"
        "So a Werk may only have a version if it is in a release of this branch. The last "
        f"release of this branch (VERSION {current_version}) is {last_release}, and these "
        "Werks are not in it. Have you fetched the latest tags?"
    )


def test_released_werks_keep_their_version() -> None:
    current_version = Version.from_str(__version__)
    burned_release = _burned_release_tag(_git_repo(), current_version)
    if burned_release is None:
        pytest.skip(f"No release of {current_version.base} whose burn commit has to be merged")

    werk_ids = _werk_ids_released_without_version(repo_path() / ".werks", burned_release)

    assert not werk_ids, (
        f"These Werks are in {burned_release}, but currently have no version: "
        f"{', '.join(map(str, werk_ids))}\n"
        f"If the burn commit of {burned_release} is missing on this branch, pick it. Otherwise, "
        "add the version of the first release that contains them to these Werks.\n\n"
        f"{BURN_THE_WERKS}\n\n"
        "Without a version, the burn after the next release writes the wrong version into them."
    )


def _werk_ids_released_without_version(
    werks_dir: Path, burned_release: git.TagReference
) -> list[int]:
    werk_ids_in_burned_release = set(_werk_ids_in_tag(burned_release))
    return sorted(
        werk.id
        for werk in load_raw_files(werks_dir)
        if werk.version is None and werk.id in werk_ids_in_burned_release
    )


def _burned_release_tag(repo: git.Repo, current_version: Version) -> git.TagReference | None:
    releases = sorted(
        _releases_with_same_base(list(_releases_up_to(repo, current_version)), current_version),
        key=lambda release: release.version,
    )
    if not releases:
        return None
    newest_version = releases[-1].version
    burned_releases = [release for release in releases if release.version != newest_version]
    return burned_releases[-1].tag if burned_releases else None


def _werk_ids_added_with_version(werks_dir: Path, last_release: git.TagReference) -> list[int]:
    werk_ids_in_last_release = set(_werk_ids_in_tag(last_release))
    return sorted(
        werk.id
        for werk in load_raw_files(werks_dir)
        if werk.version is not None
        and werk.id not in werk_ids_in_last_release
        and werk.id not in HALL_OF_SHAME
    )


def _werk_ids_in_tag(tag: git.TagReference) -> Iterator[int]:
    for blob in (tag.commit.tree / ".werks").blobs:
        if match := WERK_FILE_NAME_RE.fullmatch(blob.name):
            yield int(match.group(1))


def _last_release_tag(repo: git.Repo, current_version: Version) -> git.TagReference:
    releases = sorted(_releases_up_to(repo, current_version), key=lambda release: release.version)
    assert releases, f"Found no release tag up to {current_version}, are the git tags fetched?"

    newest_release = releases[-1]
    if newest_release.version.base == current_version.base:
        return newest_release.tag

    # This base has no release yet, as on master: the newest release is of the previous base,
    # and the first release of that base is the one that was branched off master.
    return next(_releases_with_same_base(releases, newest_release.version)).tag


def _releases_up_to(repo: git.Repo, current_version: Version) -> Iterator[Release]:
    for tag in repo.tags:
        match = FINAL_RELEASE_TAG_RE.fullmatch(tag.name)
        if match is None:
            continue
        version = Version.from_str(match.group(1))
        if version <= current_version:
            yield Release(version, tag)


def _releases_with_same_base(releases: Sequence[Release], version: Version) -> Iterator[Release]:
    for release in releases:
        if release.version.base == version.base:
            yield release


def _git_repo() -> git.Repo:
    repo = git.Repo(repo_path())
    # https://git-scm.com/docs/git-config#Documentation/git-config.txt-GITCONFIGCOUNT
    repo.git.update_environment(
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*"
    )
    return repo


# ---------------------------------------------------------------------------------------------
# The tests above check the Werks of this repository. The tests below check their rules on a
# fake git repository.
# ---------------------------------------------------------------------------------------------


def test_werk_burned_after_the_last_release_may_have_a_version(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _branch_off(repo, "release/2.5.0p4")
    _tag(repo, "v2.5.0p4")
    burn = _burn_werks(repo, "2.5.0p4")
    _switch_to(repo, "2.5.0")
    _cherry_pick(repo, burn)

    reported = _werks_reported(repo, current_version="2.5.0p5")

    assert reported == []


def test_werk_added_after_the_release_branch_was_cut_must_not_have_a_version(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _branch_off(repo, "release/2.5.0p4")
    _tag(repo, "v2.5.0p4")
    _switch_to(repo, "2.5.0")
    _commit_werk(repo, 2, version="2.5.0p4")

    reported = _werks_reported(repo, current_version="2.5.0p5")

    assert reported == [2]


def test_werk_burned_with_the_first_release_of_a_version_branch_may_have_a_version_on_master(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path, branch="master")
    _commit_werk(repo, 1)
    _branch_off(repo, "2.5.0")
    _tag(repo, "v2.5.0b1")
    burn = _burn_werks(repo, "2.5.0b1")
    _switch_to(repo, "master")
    _cherry_pick(repo, burn)

    reported = _werks_reported(repo, current_version="3.0.0b1")

    assert reported == []


def test_werk_released_in_a_patch_release_must_not_have_a_version_on_master(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path, branch="master")
    _commit_werk(repo, 1)
    _branch_off(repo, "2.5.0")
    _tag(repo, "v2.5.0b1")
    _commit_werk(repo, 2)
    _tag(repo, "v2.5.0p16")
    _switch_to(repo, "master")
    _commit_werk(repo, 2, version="2.5.0p16")

    reported = _werks_reported(repo, current_version="3.0.0b1")

    assert reported == [2]


def test_release_candidate_is_no_release(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _tag(repo, "v2.5.0p22")
    _commit_werk(repo, 2, version="2.5.0p23")
    _tag(repo, "v2.5.0p23-rc1")

    reported = _werks_reported(repo, current_version="2.5.0p23")

    assert reported == [2]


def test_release_of_a_newer_version_does_not_count(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, branch="master")
    _commit_werk(repo, 1)
    _branch_off(repo, "2.4.0")
    _tag(repo, "v2.4.0p42")
    _switch_to(repo, "master")
    _commit_werk(repo, 2)
    _branch_off(repo, "2.5.0")
    _tag(repo, "v2.5.0p22")
    _switch_to(repo, "2.4.0")
    _commit_werk(repo, 2, version="2.4.0p43")

    reported = _werks_reported(repo, current_version="2.4.0p44")

    assert reported == [2]


def test_werk_burned_before_a_security_release_may_keep_its_version(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _branch_off(repo, "release/2.5.0p4")
    _tag(repo, "v2.5.0p4")
    burn_of_2_5_0p4 = _burn_werks(repo, "2.5.0p4")
    _branch_off(repo, "sec-release/2.5.0p5")
    _commit_werk(repo, 2)
    _tag(repo, "v2.5.0p5")
    burn_of_2_5_0p5 = _burn_werks(repo, "2.5.0p5")
    _switch_to(repo, "2.5.0")
    _cherry_pick(repo, burn_of_2_5_0p4)
    _commit_werk(repo, 2)
    _cherry_pick(repo, burn_of_2_5_0p5)

    reported = _werks_reported(repo, current_version="2.5.0p6")

    assert reported == []


def test_released_werk_that_lost_its_version_is_reported(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _tag(repo, "v2.5.0p4")
    _burn_werks(repo, "2.5.0p4")
    _remove_version(repo, 1)
    _tag(repo, "v2.5.0p5")

    reported = _released_werks_reported(repo, current_version="2.5.0p6")

    assert reported == [1]


def test_released_werk_without_version_is_not_reported_while_its_burn_is_in_review(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path, branch="2.5.0")
    _commit_werk(repo, 1)
    _tag(repo, "v2.5.0p4")
    _burn_werks(repo, "2.5.0p4")
    _commit_werk(repo, 2)
    _tag(repo, "v2.5.0p5")

    reported = _released_werks_reported(repo, current_version="2.5.0p6")

    assert reported == []


AUTHOR = git.Actor("Werk Author", "werk.author@example.com")


def _werks_reported(repo: git.Repo, current_version: str) -> list[int]:
    last_release = _last_release_tag(repo, Version.from_str(current_version))
    return _werk_ids_added_with_version(_werks_dir(repo), last_release)


def _released_werks_reported(repo: git.Repo, current_version: str) -> list[int]:
    burned_release = _burned_release_tag(repo, Version.from_str(current_version))
    if burned_release is None:
        return []
    return _werk_ids_released_without_version(_werks_dir(repo), burned_release)


def _init_repo(path: Path, branch: str) -> git.Repo:
    repo = git.Repo.init(path, initial_branch=branch)
    _werks_dir(repo).mkdir()
    return repo


def _commit_werk(repo: git.Repo, werk_id: int, version: str | None = None) -> None:
    werk_file = _werks_dir(repo) / f"{werk_id}.md"
    werk_file.write_text(_werk_markdown(version))
    repo.index.add([str(werk_file)])
    repo.index.commit(f"Add werk {werk_id}", author=AUTHOR, committer=AUTHOR, skip_hooks=True)


def _remove_version(repo: git.Repo, werk_id: int) -> None:
    _commit_werk(repo, werk_id)


def _burn_werks(repo: git.Repo, version: str) -> git.Commit:
    for werk_file in _werks_dir(repo).iterdir():
        if load_werk(file_content=werk_file.read_text(), file_name=werk_file.name).version is None:
            werk_file.write_text(_werk_markdown(version))
            repo.index.add([str(werk_file)])
    return repo.index.commit(
        f"Burn werk version after release of {version}",
        author=AUTHOR,
        committer=AUTHOR,
        skip_hooks=True,
    )


def _cherry_pick(repo: git.Repo, commit: git.Commit) -> None:
    repo.git.checkout(commit.hexsha, "--", *map(str, commit.stats.files))
    repo.index.commit(
        f"Cherry-pick {commit.hexsha}", author=AUTHOR, committer=AUTHOR, skip_hooks=True
    )


def _branch_off(repo: git.Repo, branch: str) -> None:
    repo.create_head(branch).checkout()


def _switch_to(repo: git.Repo, branch: str) -> None:
    repo.heads[branch].checkout()


def _tag(repo: git.Repo, name: str) -> None:
    repo.create_tag(name)


def _werks_dir(repo: git.Repo) -> Path:
    return Path(repo.working_dir) / ".werks"


def _werk_markdown(version: str | None) -> str:
    version_row = "" if version is None else f"version | {version}\n"
    return f"""[//]: # (werk v3)
# A werk title

key | value
--- | ---
date | 2026-01-01T00:00:00+00:00
{version_row}class | fix
edition | community
component | core
level | 1
compatible | yes

A description.
"""
