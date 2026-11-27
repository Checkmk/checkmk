#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""release.sh gives an image the next version tag, and only when the image changed.

The tests run the script with a registry that is a directory: a tag is a file with a digest.
"""

import os
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

_RELEASE = Path(os.environ["RELEASE"]).resolve()

_REPOSITORY = "registry.test/team/service"
_OLDER_IMAGE = "sha256:" + "a" * 64
_OLD_IMAGE = "sha256:" + "b" * 64
_NEW_IMAGE = "sha256:" + "c" * 64

# Like the push of rules_oci, it creates the repository.
_PUSH = """\
#!/usr/bin/env bash
set -o errexit -o nounset
[ "$1" = "--repository" ]
mkdir -p "$(dirname "$0")/registry/$2"
"""

_PUSH_THAT_FAILS = """\
#!/usr/bin/env bash
exit 1
"""

# Like crane, `ls` fails for a repository that does not exist.
_CRANE = """\
#!/usr/bin/env bash
set -o errexit -o nounset
registry="$(dirname "$0")/registry"
[ "$1" != "{broken_command}" ] || exit 1
case "$1" in
    ls) ls "$registry/$2" ;;
    digest) cat "$registry/${{2%:*}}/${{2##*:}}" ;;
    tag) echo "${{2#*@}}" > "$registry/${{2%%@*}}/$3" ;;
    *) exit 2 ;;
esac
"""


@dataclass(frozen=True)
class _Result:
    returncode: int
    tags: Mapping[str, str]


def _executable(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o755)
    return path


def _tags(repository: Path) -> Mapping[str, str]:
    if not repository.is_dir():
        return {}
    return {tag.name: tag.read_text().strip() for tag in repository.iterdir()}


def _release(
    tmp_path: Path,
    *,
    tags: Mapping[str, str],
    image: str,
    push: str = _PUSH,
    broken_crane_command: str = "none",
    options: Sequence[str] = ("--repository", _REPOSITORY),
    read_repository: str = _REPOSITORY,
) -> _Result:
    """Runs release.sh for `image` against a registry that holds `tags` in `_REPOSITORY`."""
    if tags:
        repository = tmp_path / "registry" / _REPOSITORY
        repository.mkdir(parents=True)
        for tag, digest in tags.items():
            (repository / tag).write_text(f"{digest}\n")
    digest_file = tmp_path / "image.digest"
    digest_file.write_text(f"{image}\n")

    completed = subprocess.run(
        [
            _RELEASE,
            _executable(tmp_path / "crane", _CRANE.format(broken_command=broken_crane_command)),
            digest_file,
            _executable(tmp_path / "push", push),
            *options,
        ],
        check=False,
    )

    return _Result(
        returncode=completed.returncode,
        tags=_tags(tmp_path / "registry" / read_repository),
    )


def test_first_image_of_a_repository_gets_the_first_version(tmp_path: Path) -> None:
    result = _release(tmp_path, tags={}, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {"1.0.1": _NEW_IMAGE}


def test_changed_image_gets_the_next_patch_number(tmp_path: Path) -> None:
    result = _release(tmp_path, tags={"1.0.1": _OLDER_IMAGE, "1.0.2": _OLD_IMAGE}, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {"1.0.1": _OLDER_IMAGE, "1.0.2": _OLD_IMAGE, "1.0.3": _NEW_IMAGE}


def test_unchanged_image_gets_no_new_tag(tmp_path: Path) -> None:
    result = _release(tmp_path, tags={"1.0.1": _OLD_IMAGE, "1.0.2": _NEW_IMAGE}, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {"1.0.1": _OLD_IMAGE, "1.0.2": _NEW_IMAGE}


def test_image_of_an_older_version_gets_a_new_tag(tmp_path: Path) -> None:
    result = _release(tmp_path, tags={"1.0.1": _NEW_IMAGE, "1.0.2": _OLD_IMAGE}, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {"1.0.1": _NEW_IMAGE, "1.0.2": _OLD_IMAGE, "1.0.3": _NEW_IMAGE}


@pytest.mark.parametrize(
    ("lower", "highest", "expected"),
    [
        pytest.param("1.0.9", "1.0.10", "1.0.11", id="patch is a number"),
        pytest.param("1.9.3", "1.10.3", "1.10.4", id="minor is a number"),
        pytest.param("9.6.3", "10.6.3", "10.6.4", id="major is a number"),
        pytest.param("1.0.9", "1.1.5", "1.1.6", id="minor counts before patch"),
        pytest.param("1.9.9", "2.6.3", "2.6.4", id="major counts before minor"),
        pytest.param("1.0.9", "2.0.0", "2.0.1", id="patch zero"),
    ],
)
def test_next_version_follows_the_highest_version(
    tmp_path: Path, lower: str, highest: str, expected: str
) -> None:
    result = _release(tmp_path, tags={lower: _OLDER_IMAGE, highest: _OLD_IMAGE}, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {lower: _OLDER_IMAGE, highest: _OLD_IMAGE, expected: _NEW_IMAGE}


def test_tags_of_another_form_are_no_versions(tmp_path: Path) -> None:
    other_tags = {
        "123456789012": _OLD_IMAGE,
        "latest": _OLD_IMAGE,
        "v7": _OLD_IMAGE,
        "7.7": _OLD_IMAGE,
        "7.7.7.7": _OLD_IMAGE,
        "7.7.07": _OLD_IMAGE,
        "7.7.7-rc1": _OLD_IMAGE,
    }

    result = _release(tmp_path, tags=other_tags, image=_NEW_IMAGE)

    assert result.returncode == 0
    assert result.tags == {**other_tags, "1.0.1": _NEW_IMAGE}


def test_last_repository_option_replaces_the_first(tmp_path: Path) -> None:
    result = _release(
        tmp_path,
        tags={"1.0.1": _OLD_IMAGE},
        image=_NEW_IMAGE,
        options=("--repository", _REPOSITORY, "--repository", "localhost/other"),
        read_repository="localhost/other",
    )

    assert result.returncode == 0
    assert result.tags == {"1.0.1": _NEW_IMAGE}


def test_no_version_tag_when_the_push_fails(tmp_path: Path) -> None:
    result = _release(tmp_path, tags={"1.0.1": _OLD_IMAGE}, image=_NEW_IMAGE, push=_PUSH_THAT_FAILS)

    assert result.returncode != 0
    assert result.tags == {"1.0.1": _OLD_IMAGE}


def test_no_version_tag_when_the_tag_list_fails(tmp_path: Path) -> None:
    result = _release(
        tmp_path, tags={"1.0.1": _OLD_IMAGE}, image=_NEW_IMAGE, broken_crane_command="ls"
    )

    assert result.returncode != 0
    assert result.tags == {"1.0.1": _OLD_IMAGE}


def test_no_version_tag_when_the_last_version_is_not_readable(tmp_path: Path) -> None:
    result = _release(
        tmp_path, tags={"1.0.1": _OLD_IMAGE}, image=_NEW_IMAGE, broken_crane_command="digest"
    )

    assert result.returncode != 0
    assert result.tags == {"1.0.1": _OLD_IMAGE}
