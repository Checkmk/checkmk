#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from cmk.repo_checks.repo_checks import main

GPL_HEADER = """#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""


def _deballast_spec(tmp_path: Path, app_src: str, keep_deps: Sequence[str] = ()) -> str:
    """Spec of //pkg:app with the given src and a dep on //dep:lib (module dep.lib)."""
    app = tmp_path / "pkg" / "app.py"
    app.parent.mkdir(exist_ok=True)
    app.write_text(app_src)
    dep_json = tmp_path / "dep.json"
    dep_json.write_text(
        json.dumps(
            {"label": "//dep:lib", "package": "dep", "imports": ["."], "srcs": ["dep/lib.py"]}
        )
    )
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "label": "//pkg:app",
                "package": "pkg",
                "imports": ["."],
                "srcs": [{"short_path": "pkg/app.py", "path": str(app), "is_source": True}],
                "dep_attr_labels": ["//dep:lib"],
                "dep_json_paths": [str(dep_json)],
                "keep_deps": list(keep_deps),
            }
        )
    )
    return str(spec)


def _file(tmp_path: Path, name: str, content: str) -> str:
    """Write a file below tmp_path and name it relative to it.

    The license header check picks the header by path, e.g. for components
    named "cloud", so the tests run in tmp_path and pass relative paths.
    """
    (tmp_path / name).write_text(content)
    return name


def _report_args(tmp_path: Path) -> list[str]:
    return [
        "--human",
        str(tmp_path / "human.out"),
        "--machine",
        str(tmp_path / "machine.report"),
        "--human-exit-code",
        str(tmp_path / "human.exit_code"),
        "--machine-exit-code",
        str(tmp_path / "machine.exit_code"),
    ]


def _args_with_a_finding_per_check(tmp_path: Path) -> list[str]:
    return [
        "--deballast-spec",
        _deballast_spec(tmp_path, "import os\n"),
        "--license-header",
        _file(tmp_path, "no_header.py", "import os\n"),
        "--python-extension",
        _file(tmp_path, "tool", "#!/usr/bin/env python3\nimport sys\nprint(sys.argv)\n"),
    ]


def _args_without_findings(tmp_path: Path) -> list[str]:
    return [
        "--deballast-spec",
        _deballast_spec(tmp_path, "import dep.lib\n"),
        "--license-header",
        _file(tmp_path, "with_header.py", GPL_HEADER),
        "--python-extension",
        _file(tmp_path, "notes", "just a plain text note, no code here\n"),
    ]


def _sarif_runs(tmp_path: Path) -> list[tuple[str, list[str]]]:
    sarif = json.loads((tmp_path / "machine.report").read_text())
    return [
        (run["tool"]["driver"]["name"], [r["ruleId"] for r in run["results"]])
        for run in sarif["runs"]
    ]


def test_reports_each_check_in_its_own_sarif_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    main(_report_args(tmp_path) + _args_with_a_finding_per_check(tmp_path))

    assert _sarif_runs(tmp_path) == [
        ("deballast", ["unused-dep"]),
        ("LicenseHeaderCheck", ["license-header"]),
        ("PythonExtensionCheck", ["python-extension"]),
    ]


def test_human_report_holds_the_findings_of_every_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    main(_report_args(tmp_path) + _args_with_a_finding_per_check(tmp_path))

    human = (tmp_path / "human.out").read_text()
    assert "//pkg:app — 1 suspected unused dep(s):" in human
    assert "LICENSE HEADER VIOLATIONS:" in human
    assert "PYTHON EXTENSION VIOLATIONS:" in human


def test_writes_result_code_one_to_both_exit_code_files_on_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    exit_code = main(_report_args(tmp_path) + _args_with_a_finding_per_check(tmp_path))

    assert (
        exit_code,
        (tmp_path / "human.exit_code").read_text(),
        (tmp_path / "machine.exit_code").read_text(),
    ) == (0, "1\n", "1\n")


def test_writes_result_code_zero_without_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    exit_code = main(_report_args(tmp_path) + _args_without_findings(tmp_path))

    assert (
        exit_code,
        (tmp_path / "human.exit_code").read_text(),
        (tmp_path / "machine.exit_code").read_text(),
    ) == (0, "0\n", "0\n")


def test_human_report_is_empty_without_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `find -size +0c` on the human reports relies on this.
    monkeypatch.chdir(tmp_path)

    main(_report_args(tmp_path) + _args_without_findings(tmp_path))

    assert (tmp_path / "human.out").read_text() == ""


def test_sarif_runs_have_no_results_without_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    main(_report_args(tmp_path) + _args_without_findings(tmp_path))

    assert _sarif_runs(tmp_path) == [
        ("deballast", []),
        ("LicenseHeaderCheck", []),
        ("PythonExtensionCheck", []),
    ]


def test_runs_only_the_given_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    main(
        _report_args(tmp_path)
        + ["--python-extension", _file(tmp_path, "tool", "#!/usr/bin/env python3\nimport os\n")]
    )

    assert _sarif_runs(tmp_path) == [("PythonExtensionCheck", ["python-extension"])]


def test_a_stale_keep_tag_alone_is_a_finding(tmp_path: Path) -> None:
    spec = _deballast_spec(tmp_path, "import dep.lib\n", keep_deps=["//dep:gone"])

    main(_report_args(tmp_path) + ["--deballast-spec", spec])

    assert (tmp_path / "human.exit_code").read_text() == "1\n"


def test_exits_one_on_findings_without_exit_code_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # aspect_rules_lint fail-on-violation mode: the action itself fails, with
    # the findings in its output.
    monkeypatch.chdir(tmp_path)
    args = ["--human", str(tmp_path / "human.out"), "--machine", str(tmp_path / "machine.report")]

    exit_code = main(args + _args_with_a_finding_per_check(tmp_path))

    assert (exit_code, capsys.readouterr().err) == (1, (tmp_path / "human.out").read_text())


def test_rejects_a_single_exit_code_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = [
        "--human",
        str(tmp_path / "human.out"),
        "--machine",
        str(tmp_path / "machine.report"),
        "--human-exit-code",
        str(tmp_path / "human.exit_code"),
    ]

    with pytest.raises(SystemExit) as excinfo:
        main(args)

    assert excinfo.value.code == 2
    assert "must be given together" in capsys.readouterr().err


def test_exits_zero_silently_without_findings_or_exit_code_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    args = ["--human", str(tmp_path / "human.out"), "--machine", str(tmp_path / "machine.report")]
    args += _args_without_findings(tmp_path)

    exit_code = main(args)

    assert (exit_code, capsys.readouterr().err) == (0, "")


def test_rejects_a_call_without_checks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(_report_args(tmp_path))

    assert excinfo.value.code == 2
    assert "at least one of" in capsys.readouterr().err


def test_reads_arguments_from_a_param_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The aspect passes its arguments in a Bazel param file, one per line.
    monkeypatch.chdir(tmp_path)
    param_file = tmp_path / "params"
    param_file.write_text(
        "\n".join(_report_args(tmp_path) + _args_with_a_finding_per_check(tmp_path)) + "\n"
    )

    main([f"@{param_file}"])

    assert (tmp_path / "human.exit_code").read_text() == "1\n"
