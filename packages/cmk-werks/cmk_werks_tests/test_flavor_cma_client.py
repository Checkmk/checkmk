#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

import pytest
from git.repo import Repo

from cmk.werks.flavor.cma_client import CmaClientFlavor, VERSION_FILE, WERKS_PARENT
from cmk.werks.tool.collect import main as collect
from cmk.werks.tool.error import WerkError
from cmk.werks.tool.flavor_registry import get_flavor, load_config
from cmk.werks.tool.utils.burn import main as burn

from .test_cli_e2e import latest_commit_subject, write_secret, write_stash

CLIENT_WERK = """[//]: # (werk v3)
# The client explains features the appliance does not know yet

key        | value
---------- | ---
date       | 2026-11-28T10:00:00+00:00
class      | feature
component  | library
level      | 1
compatible | yes

A description.
"""

CONFIG = """
flavor = "cma_client"
components = [("library", "Library"), ("cli", "Command line interface")]
classes = [
    ("feature", "New feature", ""),
    ("fix", "Bug fix", "FIX"),
    ("security", "Security fix", "SEC"),
]
levels = [("1", "Trivial change"), ("2", "Prominent change"), ("3", "Major change")]
compatible = [("yes", "Compatible"), ("no", "Incompatible")]
online_url = "https://checkmk.com/werk/%d"
# Unreachable: the tests must not reserve werk IDs at the real server
werk_ids_server_url = "http://127.0.0.1:1"
"""


def _version_module(version: str) -> str:
    return f'"""The client"""\n\n__version__ = "{version}"\n'


def _client_files(version: str, werks: Mapping[str, str]) -> dict[str, str]:
    return {
        f"{WERKS_PARENT}/{VERSION_FILE}": _version_module(version),
        f"{WERKS_PARENT}/.werks/config": CONFIG,
        **{f"{WERKS_PARENT}/.werks/{name}": content for name, content in werks.items()},
    }


def _init_repo(path: Path) -> Repo:
    repo = Repo.init(path)
    writer = repo.config_writer()
    writer.set_value("user", "email", "git@example.com")
    writer.set_value("user", "name", "git")
    writer.release()
    return repo


def _commit(repo: Repo, files: Mapping[str, str]) -> str:
    root = Path(repo.working_dir)
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")
    repo.index.add(list(files))
    return repo.index.commit("commit").hexsha


def _write(root: Path, files: Mapping[str, str]) -> None:
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content, encoding="utf-8")


def test_a_werk_without_edition_is_loaded_as_community() -> None:
    werk = CmaClientFlavor().load_werk(file_content=CLIENT_WERK, file_name="12345.md")

    assert werk.edition == "community"
    assert werk.to_json_dict()["edition"] == "community"
    assert werk.version is None


def test_a_werk_of_another_edition_is_rejected() -> None:
    content = CLIENT_WERK.replace("component  | library", "component  | library\nedition    | pro")

    with pytest.raises(WerkError):
        CmaClientFlavor().load_werk(file_content=content, file_name="12345.md")


def test_only_werk_v3_is_accepted() -> None:
    content = CLIENT_WERK.replace("(werk v3)", "(werk v2)")

    with pytest.raises(WerkError, match="have to be werk v3"):
        CmaClientFlavor().load_werk(file_content=content, file_name="12345.md")


def test_the_version_is_the_one_of_the_client(tmp_path: Path) -> None:
    _write(tmp_path, {VERSION_FILE: _version_module("0.2.0")})

    assert CmaClientFlavor().read_current_version(tmp_path) == "0.2.0"


def test_a_directory_without_client_has_no_version(tmp_path: Path) -> None:
    assert CmaClientFlavor().read_current_version(tmp_path) is None


def test_the_config_needs_no_editions(tmp_path: Path) -> None:
    _write(tmp_path, {VERSION_FILE: _version_module("0.2.0"), ".werks/config": CONFIG})

    config = load_config(tmp_path / ".werks/config", tmp_path)

    assert config.flavor == "cma_client"
    assert config.current_version == "0.2.0"
    assert config.edition_choices() == []


def test_the_werks_are_collected_from_the_client_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "repo")
    released = CLIENT_WERK.replace(
        "date       | 2026-11-28T10:00:00+00:00",
        "date       | 2026-11-28T10:00:00+00:00\nversion    | 0.1.0",
    )
    commit = _commit(
        repo,
        {
            # The firmware of the appliance repository has its own werks and version
            "cma-defines": "VERSION=1.7.28\n",
            ".werks/9652": "Title: A firmware werk\n",
            **_client_files("0.2.0", {"20001.md": released, "20002.md": CLIENT_WERK}),
        },
    )

    collect(get_flavor("cma_client"), Path(repo.working_dir), {"master": commit})
    collected = json.loads(capsys.readouterr().out)

    assert set(collected) == {"20001", "20002"}
    # A burned version stays, a werk without version is released with the next version
    assert collected["20001"]["versions"] == {"master": "0.1.0"}
    assert collected["20002"]["versions"] == {"master": "0.2.0"}
    assert collected["20002"]["product"] == "cma_client"
    assert collected["20002"]["edition"] == "community"


def test_a_branch_without_the_client_is_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "repo")
    before = _commit(repo, {"cma-defines": "VERSION=1.7.27\n"})
    master = _commit(repo, _client_files("0.1.0", {"20001.md": CLIENT_WERK}))

    collect(get_flavor("cma_client"), Path(repo.working_dir), {"1.7": before, "master": master})

    assert json.loads(capsys.readouterr().out)["20001"]["versions"] == {"master": "0.1.0"}


def test_burning_writes_the_client_version_into_new_werks(tmp_path: Path) -> None:
    client = tmp_path / WERKS_PARENT
    _write(tmp_path, _client_files("0.2.0", {"20002.md": CLIENT_WERK}))

    burn(client)

    werk = CmaClientFlavor().load_werk(
        file_content=(client / ".werks/20002.md").read_text(), file_name="20002.md"
    )
    assert werk.version == "0.2.0"


def test_a_new_werk_is_created_and_committed_in_the_client_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [20003])
    repo_path = tmp_path / "repo"
    repo = _init_repo(repo_path)
    # The repository has werks of its own at its root
    _commit(repo, {".werks/first_free": "9664\n", **_client_files("0.2.0", {})})
    client = repo_path / WERKS_PARENT

    with mock.patch.dict(os.environ, {"HOME": str(home), "EDITOR": "true"}):
        completed = subprocess.run(
            [sys.executable, "-m", "cmk.werks.tool", "new"],
            # title, class, component, level, compatible
            input="A client change\nf\nl\n1\nc\n",
            capture_output=True,
            text=True,
            cwd=client,
            check=False,
            timeout=30,
        )

    assert completed.returncode == 0, completed.stderr
    assert latest_commit_subject(repo_path) == "20003 A client change"
    committed = set(repo.head.commit.stats.files)
    assert committed == {f"{WERKS_PARENT}/.werks/20003.md"}
    werk = (client / ".werks/20003.md").read_text()
    assert "edition" not in werk
    assert "version" not in werk
