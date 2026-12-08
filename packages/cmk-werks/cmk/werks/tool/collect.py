#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import re
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from git.objects.blob import Blob
from git.objects.commit import Commit
from git.objects.tree import Tree
from git.repo import Repo

from cmk.werks.tool import parse_werk

from .constants import NON_WERK_FILES_IN_WERK_FOLDER
from .flavor import Flavor
from .models import AllWerks, WebsiteWerkV2, WebsiteWerkV3
from .parse import WerkV2ParseResult, WerkV3ParseResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _TreePath:
    """A path in the tree of a git commit, as a MinimalPath"""

    tree: Tree
    path: str = ""

    def __truediv__(self, key: str) -> _TreePath:
        return _TreePath(self.tree, f"{self.path}/{key}" if self.path else key)

    def _blob(self) -> Blob | None:
        try:
            blob = self.tree[self.path]
        except KeyError:
            return None
        return blob if isinstance(blob, Blob) else None

    def is_file(self) -> bool:
        return self._blob() is not None

    def read_bytes(self) -> bytes:
        if (blob := self._blob()) is None:
            raise FileNotFoundError(self.path)
        content: bytes = blob.data_stream.stream.read()
        return content


def branch_name_to_sort(branch_name: str) -> tuple[str | int, ...]:
    """
    >>> sorted(["master", "2.1.0", "main", "2.1.0i1"], key=branch_name_to_sort)
    ['2.1.0i1', '2.1.0', 'main', 'master']

    """
    if branch_name in {"master", "main"}:
        return (99, 99, 99, 99, branch_name)
    result = re.match(r"(\d+)\.(\d+)\.(\d+)(i(\d))?$", branch_name)
    if not result:
        logger.info("can not sort branch %(branch)s", {"branch": branch_name})
        return (0, 0, 0, 0, branch_name)
    major, minor, patch, _, innovation = result.groups()
    if innovation is None:
        innovation = 99
    return (int(major), int(minor), int(patch), int(innovation), branch_name)


class WerkFile(NamedTuple):
    file_name: str
    file_content: bytes


def _get_branches(
    r: Repo, c: Flavor, branch_replacement: Mapping[str, str]
) -> Iterable[tuple[str, Commit]]:
    if branch_replacement:
        for branch, rev in branch_replacement.items():
            yield branch, r.commit(rev)
        return

    for ref in r.remote().refs:
        if not ref.name.startswith("origin/"):
            logger.info(
                "ignoring ref %(ref)s (only considering one from remote origin)", {"ref": ref}
            )
            continue

        branch_name = ref.name.removeprefix("origin/")
        if not re.match(c.branch_regex, branch_name):
            logger.info(
                "ignoring branch %(branch)s (does not match regex)", {"branch": branch_name}
            )
            continue
        yield branch_name, ref.commit


# TODO: Once every werk is created without a version, a security werk is
# released exactly when its file has a version (burn-werks writes it after
# the release). Then the tags are no longer needed here. Until then,
# security werks created with a version are legit, so check the tags.
def _released_werk_ids(r: Repo, c: Flavor, branch_name: str) -> set[int]:
    werk_ids = set()
    release_tags = [tag for tag in r.tags if c.tag_belongs_to_branch(tag.name, branch_name)]
    if not release_tags and branch_name not in {"master", "main"}:
        logger.warning(
            "no release tag of branch %(branch)s, embargoing its security werks",
            {"branch": branch_name},
        )
    for tag in release_tags:
        try:
            werks = tag.commit.tree[".werks"]
        except KeyError:
            continue
        for werk_file in werks.blobs:
            if (werk_id_str := werk_file.name.removesuffix(".md")).isdigit():
                werk_ids.add(int(werk_id_str))
    return werk_ids


def _parse_werk(
    c: Flavor, werk_id: int, branch: str, werk_file: WerkFile
) -> tuple[str, WerkV2ParseResult | WerkV3ParseResult]:
    werk_string = c.adapt_werk_string(werk_file.file_content.decode("utf-8"), werk_id)
    try:
        parsed = parse_werk(werk_string, werk_file.file_name, v1_defaults=c.v1_defaults)
    except Exception as e:
        raise RuntimeError(
            f"could not parse werk {werk_file.file_name} from branch {branch} of flavor {c.name}"
        ) from e
    return werk_string, parsed


def _is_security(c: Flavor, werk_id: int, branch: str, werk_file: WerkFile) -> bool:
    _werk_string, parsed = _parse_werk(c, werk_id, branch, werk_file)
    return parsed.metadata.get("class") == "security"


def main(flavor: Flavor, repo_path: Path, branches: Mapping[str, str]) -> None:
    logging.basicConfig()
    c = flavor

    defines_make_version_by_branch: dict[str, str] = {}
    werk_files_by_id_and_branch: dict[int, dict[str, WerkFile]] = defaultdict(dict)
    r = Repo(repo_path)
    for branch_name, ref in _get_branches(r, c, branches):
        tree = r.tree(ref)
        if c.werks_parent:
            # The werks of some flavors live in a subdirectory of the repository
            try:
                subtree = tree[c.werks_parent]
            except KeyError:
                subtree = None
            if not isinstance(subtree, Tree):
                logger.warning(
                    "no directory %(parent)s in branch %(branch)s",
                    {"parent": c.werks_parent, "branch": branch_name},
                )
                continue
            tree = subtree

        version = flavor.read_current_version(_TreePath(tree))
        if version is None:
            logger.warning(
                "could not determine the next release version in branch %(branch)s",
                {"branch": branch_name},
            )
            continue

        defines_make_version_by_branch[branch_name] = version

        try:
            werks = tree[".werks"]
        except KeyError:
            logger.warning("no .werks folder in branch %(branch)s", {"branch": branch_name})
            continue

        released_werk_ids = _released_werk_ids(r, c, branch_name)
        for werk_file in werks.blobs:
            werk_id_str = werk_file.name.removesuffix(".md")
            try:
                werk_id = int(werk_id_str)
            except ValueError as e:
                if werk_file.name in NON_WERK_FILES_IN_WERK_FOLDER:
                    continue
                raise RuntimeError(
                    f"Found unexpected file {werk_file.name!r} in branch {branch_name!r}"
                ) from e
            branch_werk_file = WerkFile(
                file_name=werk_file.name, file_content=werk_file.data_stream.read()
            )
            if werk_id not in released_werk_ids and _is_security(
                c, werk_id, branch_name, branch_werk_file
            ):
                continue
            werk_files_by_id_and_branch[werk_id][branch_name] = branch_werk_file

    werk_string = None
    all_werks_by_id: dict[str, WebsiteWerkV2 | WebsiteWerkV3] = {}
    for werk_id, werk_by_branch in werk_files_by_id_and_branch.items():
        versions: dict[str, str] = {}
        # werks are defined multiple times, the werk that is defined in the "latest" branch wins.
        # that's why we sort here by branch name...
        for branch, werk_file in sorted(
            werk_by_branch.items(), key=lambda i: branch_name_to_sort(i[0])
        ):
            werk_string, parsed = _parse_werk(c, werk_id, branch, werk_file)
            if (werk_version := parsed.metadata.get("version")) is None:
                # if there is no version in the werk itself,
                # we assume the werk will be released with the next release
                werk_version = defines_make_version_by_branch[branch]
            versions[c.cleanup_branch_name(branch)] = werk_version

        try:
            # and here we simply access variables of the latest werk iteration above.
            assert werk_string is not None
            werk = flavor.load_werk(
                file_content=werk_string, file_name=werk_file.file_name
            )  # this could be optimized, as we now parse the werk twice.
        except Exception as e:
            raise RuntimeError(f"could not load werk {werk_id} from flavor {flavor.name}") from e

        werk_dict = {k: v for k, v in werk.to_json_dict().items() if v is not None}
        werk_dict.pop("version", None)
        all_werks_by_id[str(werk_id)] = WebsiteWerkV3.model_validate(
            werk_dict | {"versions": versions, "product": flavor.name}
        )

    if not all_werks_by_id:
        raise RuntimeError("Expected to collect at least one Werk, but it's completely empty.")

    sys.stdout.write(AllWerks.dump_json(all_werks_by_id, by_alias=True).decode("utf-8") + "\n")
