# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest
from qemu_windows.tier import (
    cmd_literal,
    read_file_named_in,
    read_list,
    SecretFileError,
    skip_args,
    wrapper,
)


def test_calls_a_cmd_script_with_its_args() -> None:
    task = wrapper("bzl-reg-1-2", "run-suite.cmd", ["regression"], {})

    assert task.splitlines()[-1] == r'call "C:\bzl-reg-1-2\run-suite.cmd" regression'


def test_runs_a_ps1_script_with_windows_powershell() -> None:
    task = wrapper("bzl-msi-1-2", "scripts/run.ps1", ["-Code", "X"], {})

    assert task.splitlines()[-1] == (
        "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass"
        r' -File "C:\bzl-msi-1-2\scripts\run.ps1" -Code X'
    )


def test_sets_env_after_the_guest_directory_it_may_refer_to() -> None:
    lines = wrapper("bzl-reg-1-2", "run.cmd", [], {"BASE": r"%QEMU_GDIR%\base"}).splitlines()

    assert lines.index(r'set "BASE=%QEMU_GDIR%\base"') > lines.index(
        r'set "QEMU_GDIR=C:\bzl-reg-1-2"'
    )


def test_quotes_env_values_so_cmd_exe_metacharacters_stay_literal() -> None:
    lines = wrapper("bzl-int-1-2", "run.cmd", [], {"CMK_VERSION": "2.5.0 & co"}).splitlines()

    assert 'set "CMK_VERSION=2.5.0 & co"' in lines


def test_has_the_crlf_line_ends_cmd_exe_needs() -> None:
    task = wrapper("bzl-reg-1-2", "run.cmd", [], {"BASE": "x"})

    assert task.count("\r\n") == task.count("\n") > 0


def test_list_files_drop_comments_blanks_and_whitespace(tmp_path: Path) -> None:
    path = tmp_path / "excluded.txt"
    path.write_bytes(b"# why\r\n\r\n  Test.One \r\n#Test.Two\nTest.Three\n")

    assert read_list(path) == ["Test.One", "Test.Three"]


def test_comment_only_list_file_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "excluded.txt"
    path.write_text("# nothing excluded\n")

    assert not read_list(path)


def test_skip_args_pass_each_name_to_libtest_as_a_skip() -> None:
    assert skip_args(["test_a", "test_b"]) == ["--skip", "test_a", "--skip", "test_b"]


def test_cmd_literal_doubles_the_percent_signs_cmd_exe_would_expand() -> None:
    task = wrapper("bzl-ora-1-2", "run.cmd", [], {"ENDPOINT": cmd_literal("h:u:p&|<>^%x%")})

    assert 'set "ENDPOINT=h:u:p&|<>^%%x%%"' in task.splitlines()


def test_cmd_literal_refuses_a_double_quote() -> None:
    with pytest.raises(ValueError, match="double quote"):
        cmd_literal('pass"word')


def test_cmd_literal_refuses_a_line_break() -> None:
    with pytest.raises(ValueError, match="line break") as e:
        cmd_literal("# comment\nh:u:p")

    assert "h:u:p" not in str(e.value)


def test_read_file_named_in_reads_the_named_file_before_the_default(tmp_path: Path) -> None:
    (named := tmp_path / "named").write_text("  h:u:p\n")
    (default := tmp_path / "default").write_text("localhost:u:p")

    assert read_file_named_in({"S_FILE": str(named)}, "S_FILE", default) == "h:u:p"


def test_read_file_named_in_reads_the_default_without_the_variable(tmp_path: Path) -> None:
    (default := tmp_path / "default").write_text("localhost:u:p")

    assert read_file_named_in({}, "S_FILE", default) == "localhost:u:p"


def test_read_file_named_in_shows_nothing_of_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    (path := tmp_path / "secret").write_bytes(b"h:u:S\xe9CRET")

    with pytest.raises(SecretFileError) as e:
        read_file_named_in({"S_FILE": str(path)}, "S_FILE")

    assert str(e.value) == f"S_FILE: {path} is not UTF-8 text"
    assert e.value.__cause__ is None and e.value.__suppress_context__
