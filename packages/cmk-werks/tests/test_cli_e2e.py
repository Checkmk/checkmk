#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from git.repo import Repo

from cmk.werks.tool import parse_werk
from cmk.werks.tool.cli import get_werk_file_version
from cmk.werks.tool.cli.stash import Stash
from cmk.werks.tool.parse import WerkV2ParseResult, WerkV3ParseResult

from ._werk_files import werk_text


def initialize_werks_project(
    path: Path,
    *,
    first_free: int,
    commit: bool = True,
    werk_ids_server_url: str | None = None,
) -> Repo:
    path.mkdir()
    werks = path / ".werks"
    werks.mkdir()
    (werks / "first_free").write_text(f"{first_free}\n")
    extra_options = []
    if commit is False:
        extra_options.append("create_commit = False")
    if werk_ids_server_url is not None:
        extra_options.append(f'werk_ids_server_url = "{werk_ids_server_url}"')
    extra_config = "\n".join(extra_options)
    (werks / "config").write_text(f"""
flavor = "cmk"
editions = [("community", "COMMUNITY")]
components = [("ccc", "CCC")]
edition_components = {"{}"}
classes = [
    ("feature", "New feature", ""),
    ("fix", "Bug fix", "FIX"),
    ("security", "Security fix", "SEC"),
]
levels = [
    ("1", "Trivial change"),
    ("2", "Prominent change"),
    ("3", "Major change"),
]
compatible = [
    ("yes", "Compatible"),
    ("no", "Incompatible"),
]
online_url = "https://checkmk.com/werk/%d"
current_version = "0.1.0"
{extra_config}
    """)
    Repo.init(path)
    repo = Repo(path)
    (path / "README.md").write_text("# repo")
    cw = repo.config_writer()
    cw.set_value("user", "email", "git@example.com")
    cw.set_value("user", "name", "git")
    cw.release()
    repo.index.add(["README.md", ".werks/first_free"])
    repo.index.commit("initial commit")
    return repo


def call_output(*args: str, home: Path, cwd: Path) -> tuple[int, str]:
    # HOME and the working directory are handed to the subprocess, so the test process
    # neither has to be patched nor left in a different directory
    completed = subprocess.run(
        ["python", "-m", "cmk.werks.tool", *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        env=os.environ | {"HOME": str(home)},
    )
    return completed.returncode, completed.stdout


def write_secret(home: Path, mode: int = 0o600) -> Path:
    secret = home / ".config/cmk-werks/secret"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("s3cret")
    secret.chmod(mode)
    return secret


def read_log(home: Path) -> list[str]:
    # every line is "<CMKFormatter timestamp, logger and level> <the entry itself>"
    log_file = home / ".local/state/cmk-werks/werk-ids.log"
    return [line.split("[INFO] ", 1)[1] for line in log_file.read_text().splitlines()]


def write_stash(home: Path, ids: list[int]) -> Path:
    stash_file = home / ".local/state/cmk-werks/reserved-ids"
    stash_file.parent.mkdir(parents=True, exist_ok=True)
    stash_file.write_text(Stash(ids=ids).model_dump_json(by_alias=True))
    return stash_file


def latest_commit_subject(repo_path: Path) -> str:
    repo = Repo(repo_path)
    message = repo.head.commit.message
    if message is None:  # type: ignore[comparison-overlap]
        raise RuntimeError("message is none")
    if isinstance(message, bytes):
        message = message.decode("utf-8")
    return message.split("\n")[0]


def _create_werk(home: Path, repo_path: Path, title: bytes = b"some_title") -> None:
    with mock.patch.dict(os.environ, {"HOME": str(home), "EDITOR": "true"}):
        os.chdir(repo_path)
        p = subprocess.Popen(
            [sys.executable, "-m", "cmk.werks.tool", "new"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        p.communicate(input=title + b"\nf\nc\nc\n1\nc\nk\n", timeout=30)


def test_create_werk_consumes_a_reserved_id(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    stash_file = write_stash(home, [11111, 11112, 11113])

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)

    _create_werk(home, repo_path)

    assert latest_commit_subject(repo_path) == "11111 some_title"
    assert "some_title" in (repo_path / ".werks/11111.md").read_text()
    remaining = json.loads(stash_file.read_text())["ids"]
    assert remaining == [11112, 11113]


def test_create_werk_omits_the_version(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [11111])

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)

    _create_werk(home, repo_path)

    werk_file = (repo_path / ".werks/11111.md").read_text()
    assert "version" not in werk_file


def test_create_werk_commits_the_werks_folder_in_use(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [11111, 11112, 11113])

    repo_path = tmp_path / "repo"
    repo = initialize_werks_project(repo_path, first_free=11_111)
    # A part of the repository with werks of its own
    sub = repo_path / "sub"
    (sub / ".werks").mkdir(parents=True)
    (sub / ".werks/config").write_text((repo_path / ".werks/config").read_text())
    (sub / "code.py").write_text("before\n")
    repo.index.add(["sub/code.py"])
    repo.index.commit("add code")
    (sub / "code.py").write_text("after\n")

    # The werk is committed together with the change it describes
    with mock.patch.dict(os.environ, {"HOME": str(home), "EDITOR": "true"}):
        subprocess.run(
            [sys.executable, "-m", "cmk.werks.tool", "new", "code.py"],
            input=b"some_title\nf\nc\nc\n1\nc\n",
            capture_output=True,
            cwd=sub,
            check=True,
            timeout=30,
        )

    assert latest_commit_subject(repo_path) == "11111 some_title"
    assert set(repo.head.commit.stats.files) == {"sub/code.py", "sub/.werks/11111.md"}


def test_create_werk_logs_the_consumed_id(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [11111, 11112])

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)

    _create_werk(home, repo_path)

    werk_file = (repo_path / ".werks/11111.md").resolve()
    assert read_log(home)[-1] == f"launcher:bazel, action:new, werk ID:11111, werk file:{werk_file}"


def test_delete_werk_logs_the_returned_id(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    stash_file = write_stash(home, [11111, 11112])

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)
    _create_werk(home, repo_path)

    returncode, _output = call_output("delete", "11111", home=home, cwd=repo_path)

    assert returncode == 0
    assert json.loads(stash_file.read_text())["ids"] == [11111, 11112]
    assert read_log(home)[-1] == "launcher:bazel, action:delete, werk ID:11111"


def test_blame_without_an_id_blames_the_last_werk(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [11111, 11112])

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)
    _create_werk(home, repo_path)

    _returncode, output = call_output("blame", home=home, cwd=repo_path)

    assert "some_title" in output


def test_pick_without_commit_names_the_commit_to_reuse(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    write_secret(home)
    write_stash(home, [11111, 11112])

    repo_path = tmp_path / "repo"
    repo = initialize_werks_project(repo_path, first_free=11_111)
    _create_werk(home, repo_path)
    base = repo.head.commit.hexsha
    _create_werk(home, repo_path, title=b"picked_title")
    picked = repo.head.commit.hexsha
    repo.git.checkout("-b", "stable", base)

    _returncode, output = call_output("pick", "--no-commit", picked, home=home, cwd=repo_path)

    assert f"git commit -C '{picked}'" in output


def _pick_werk(tmp_path: Path, werk: str) -> WerkV2ParseResult | WerkV3ParseResult:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo"
    repo = initialize_werks_project(repo_path, first_free=11_111)
    base = repo.head.commit.hexsha
    (repo_path / ".werks/11111.md").write_text(werk, encoding="utf-8")
    repo.index.add([".werks/11111.md"])
    picked = repo.index.commit("11111 picked werk").hexsha
    repo.git.checkout("-b", "target", base)

    call_output("pick", picked, home=home, cwd=repo_path)

    return parse_werk(
        (repo_path / ".werks/11111.md").read_text(encoding="utf-8"), "11111.md", v1_defaults={}
    )


def test_pick_removes_the_version(tmp_path: Path) -> None:
    picked = _pick_werk(tmp_path, werk_text(version="2.5.0p3"))

    assert "version" not in picked.metadata


def test_pick_converts_a_werk_v2_to_v3(tmp_path: Path) -> None:
    picked = _pick_werk(tmp_path, werk_text(werk_format="v2", version="2.4.0p17", edition="cre"))

    assert isinstance(picked, WerkV3ParseResult)
    assert picked.metadata["edition"] == "community"


def test_commit_config(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=1_111_111, commit=False)
    assert latest_commit_subject(repo_path) == "initial commit"

    write_secret(home)
    write_stash(home, [1111111, 1111112])

    _create_werk(home, repo_path, title=b"some_cloud_title")

    assert latest_commit_subject(repo_path) == "initial commit"
    assert "some_cloud_title" in (repo_path / ".werks/1111111.md").read_text()


def test_status_reports_a_missing_secret(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(repo_path, first_free=11_111)

    returncode, output = call_output("status", home=home, cwd=repo_path)

    assert returncode == 1
    assert "WERK IDS" in output
    # without a secret there is nothing to authenticate with, so no request is made
    assert "not checked, no secret" in output
    assert "werk init" in output
    # the output is meant to be pasted into tickets and chats
    assert str(home) not in output
    assert "$HOME/.config/cmk-werks/secret" in output


def test_status_shows_where_the_log_is(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(repo_path, first_free=11_111)

    _returncode, output = call_output("status", home=home, cwd=repo_path)

    assert "$HOME/.local/state/cmk-werks/werk-ids.log" in output


def test_ids_runs_status(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(repo_path, first_free=11_111)

    # invocations from the days of manual reservation, arguments and all, end up in 'status'
    returncode, output = call_output("ids", "10", "--no-commit", home=home, cwd=repo_path)

    assert returncode == 1
    assert "WERK IDS" in output


def test_status_reports_an_unreachable_server(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    # port 1 refuses immediately, so the probe neither hangs nor depends on the VPN
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    write_secret(home)

    returncode, output = call_output("status", home=home, cwd=repo_path)

    assert returncode == 1
    assert "unreachable" in output
    assert "none reserved and the server is unavailable" in output


def test_status_reports_both_stash_files_instead_of_bailing_out(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    write_secret(home)
    (home / ".cmk-werk-ids").write_text(json.dumps({"ids_by_project": {"cmk": [11_111]}}))
    write_stash(home, [11_112])

    # every other command bails out in this state; status still prints the whole picture
    returncode, output = call_output("status", home=home, cwd=repo_path)

    assert returncode == 1
    assert "two stash files" in output
    assert "exists next to the current stash file" in output


def test_status_exits_zero_when_there_is_nothing_to_report(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    write_secret(home)
    write_stash(home, [11_111])

    # an unreachable server is no problem as long as there are reserved IDs left
    returncode, output = call_output("status", home=home, cwd=repo_path)

    assert returncode == 0
    assert "✓ none found" in output


def test_status_exits_zero_for_a_setup_that_is_not_migrated_yet(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    (home / ".cmk-werk-ids").write_text(json.dumps({"ids_by_project": {"cmk": [11_111]}}))

    returncode, output = call_output("status", "--json", home=home, cwd=repo_path)

    document = json.loads(output)
    assert returncode == 0
    assert document["setup"] == {"state": "legacy", "active_stash": "legacy_stash"}
    assert [problem["severity"] for problem in document["problems"]] == ["warning"]


def test_status_json_is_machine_readable(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    write_secret(home)
    write_stash(home, [11_111])

    returncode, output = call_output("status", "--json", home=home, cwd=repo_path)

    # stdout must be nothing but the document, so `werk status --json | jq` works
    document = json.loads(output)
    assert returncode == 0
    assert document["schema_version"] == 1
    assert document["setup"] == {"state": "server", "active_stash": "reserved_ids"}
    assert document["log"]["path"] == "$HOME/.local/state/cmk-werks/werk-ids.log"
    assert document["server"]["status"] == "unreachable"
    assert document["reserved_ids"]["count"] == 1
    assert document["reserved_ids"]["next_id"] == 11_111
    assert document["problems"] == []


def test_status_json_reports_problems_and_exits_non_zero(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo_cmk"
    initialize_werks_project(
        repo_path,
        first_free=11_111,
        werk_ids_server_url="http://127.0.0.1:1",
    )
    write_secret(home, mode=0o644)

    returncode, output = call_output("status", "--json", home=home, cwd=repo_path)

    document = json.loads(output)
    assert returncode == 1
    items = [problem["item"] for problem in document["problems"]]
    assert "secret" in items
    # the fix is meant to be copied, and it carries a path
    assert document["problems"][0]["fix"] == "chmod 600 $HOME/.config/cmk-werks/secret"
    # every problem points at a key of the document itself
    for item in items:
        assert item in document


def test_list_marks_the_werks_staged_in_the_checkout(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo"
    repo = initialize_werks_project(repo_path, first_free=11_111)
    (repo_path / ".werks/11111.md").write_text(werk_text(title="Committed"), encoding="utf-8")
    repo.index.add([".werks/11111.md"])
    repo.index.commit("werk 11111")
    (repo_path / ".werks/11112.md").write_text(werk_text(title="Staged"), encoding="utf-8")
    repo.index.add([".werks/11112.md"])

    _returncode, output = call_output("list", home=home, cwd=repo_path)

    assert {line.rsplit(" ", 1)[-1]: "(*)" in line for line in output.splitlines()} == {
        "Committed": False,
        "Staged": True,
    }


def test_list_rejects_a_werk_with_an_unknown_edition(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    repo_path = tmp_path / "repo"
    initialize_werks_project(repo_path, first_free=11_111)
    (repo_path / ".werks/11111.md").write_text(werk_text(edition="unknown"), encoding="utf-8")

    returncode, _output = call_output("list", "community", home=home, cwd=repo_path)

    assert returncode == 1


@pytest.mark.parametrize(
    "files, version",
    [
        pytest.param(["config"], "markdown", id="config-only"),
        pytest.param(["config", "first_free"], "markdown", id="empty"),
        pytest.param(["config", "1234"], "v1", id="v1-werks"),
        pytest.param(["config", "1234", "1235.md"], "markdown", id="mixed"),
    ],
)
def test_the_format_of_new_werks_follows_the_existing_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: list[str], version: str
) -> None:
    for name in files:
        (tmp_path / name).write_text("")
    monkeypatch.chdir(tmp_path)

    assert get_werk_file_version() == version
