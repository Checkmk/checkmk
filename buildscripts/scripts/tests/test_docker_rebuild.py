#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import io
import json
from datetime import date
from pathlib import Path

import pytest

from buildscripts.scripts.docker_rebuild import (
    bom_symlinks,
    decide,
    files_to_delete,
    Finding,
    fixed_findings,
    main,
    parse_trivy_findings,
    rebuild_file_names,
    suffixed_tag,
)

_DAY = date(2026, 12, 15)


def _report(*vulns: tuple[str, str, str]) -> dict[str, object]:
    return {
        "SchemaVersion": 2,
        "Results": [
            {
                "Target": "image (ubuntu 22.04)",
                "Class": "os-pkgs",
                "Vulnerabilities": [
                    {"VulnerabilityID": vuln_id, "PkgName": package, "Severity": severity}
                    for vuln_id, package, severity in vulns
                ],
            },
            {"Target": "usr/bin/gosu", "Class": "lang-pkgs"},
        ],
    }


def test_suffixed_tag_versions() -> None:
    assert suffixed_tag("2.5.0p20", _DAY, 17) == "2.5.0p20_20261215.17"
    assert suffixed_tag("2.5.0p23+security", _DAY, 3) == "2.5.0p23_20261215.3"
    assert suffixed_tag("3.0.0-beta.1", _DAY, 3) == "3.0.0-beta.1_20261215.3"
    assert suffixed_tag("2.4.0p45", _DAY, 1) == "2.4.0p45_20261215.1"


def test_rebuild_file_names() -> None:
    assert rebuild_file_names("ultimate", "2.5.0p20_20261215.17") == (
        "check-mk-ultimate-docker-2.5.0p20_20261215.17.tar.gz",
        "check-mk-ultimate-docker-2.5.0p20_20261215.17-bill-of-materials.json",
    )


def test_parse_trivy_findings() -> None:
    report = _report(("CVE-1", "libssl3", "HIGH"), ("CVE-2", "curl", "LOW"))
    assert parse_trivy_findings(report) == {
        Finding("CVE-1", "libssl3", "HIGH"),
        Finding("CVE-2", "curl", "LOW"),
    }


def test_parse_trivy_rejects_missing_results() -> None:
    with pytest.raises(ValueError):
        parse_trivy_findings({"SchemaVersion": 2})


def test_parse_trivy_rejects_non_list_results() -> None:
    with pytest.raises(ValueError):
        parse_trivy_findings({"Results": "broken"})


def test_parse_trivy_no_vulnerabilities() -> None:
    assert parse_trivy_findings({"Results": [{"Target": "x", "Class": "os-pkgs"}]}) == frozenset()


def test_parse_trivy_rejects_report_without_os_packages() -> None:
    """E.g. trivy does not know the OS: nothing would ever count as fixed"""
    with pytest.raises(ValueError):
        parse_trivy_findings({"Results": [{"Target": "usr/bin/gosu", "Class": "lang-pkgs"}]})
    with pytest.raises(ValueError):
        parse_trivy_findings({"Results": []})


def test_fixed_findings() -> None:
    published = frozenset({Finding("C1", "p", "HIGH"), Finding("C2", "q", "LOW")})
    rebuilt = frozenset({Finding("C2", "q", "LOW"), Finding("C3", "r", "CRITICAL")})
    assert fixed_findings(published, rebuilt) == {Finding("C1", "p", "HIGH")}


def test_a_changed_severity_is_not_a_fix() -> None:
    published = frozenset({Finding("C1", "libssl3", "MEDIUM")})
    rebuilt = frozenset({Finding("C1", "libssl3", "HIGH")})
    assert fixed_findings(published, rebuilt) == frozenset()


def test_decision_daily_needs_high_or_critical() -> None:
    assert not decide(frozenset({Finding("C1", "p", "MEDIUM")}), weekly=False, force=False).publish
    assert decide(frozenset({Finding("C1", "p", "HIGH")}), weekly=False, force=False).publish
    assert decide(frozenset({Finding("C1", "p", "CRITICAL")}), weekly=False, force=False).publish


def test_decision_weekly_any_severity() -> None:
    assert decide(frozenset({Finding("C1", "p", "LOW")}), weekly=True, force=False).publish
    assert not decide(frozenset(), weekly=True, force=False).publish


def test_decision_force() -> None:
    decision = decide(frozenset(), weekly=False, force=True)
    assert decision.publish
    assert decision.reason == "forced"


def test_decision_nothing_fixed() -> None:
    decision = decide(frozenset(), weekly=False, force=False)
    assert not decision.publish
    assert decision.reason == "no relevant update"


def test_decision_new_findings_do_not_block() -> None:
    published = frozenset({Finding("C1", "p", "CRITICAL")})
    rebuilt = frozenset({Finding("C9", "q", "CRITICAL")})
    assert decide(fixed_findings(published, rebuilt), weekly=False, force=False).publish


def _files(edition: str, version: str, builds: list[tuple[str, int]]) -> list[str]:
    return [
        f"check-mk-{edition}-docker-{version}_{day}.{number}{ext}"
        for day, number in builds
        for ext in (".tar.gz", "-bill-of-materials.json")
    ]


def test_files_to_delete_keeps_release_and_last_two() -> None:
    existing = [
        "check-mk-pro-docker-2.5.0p23.tar.gz",
        "check-mk-pro-docker-2.5.0p23-bill-of-materials.json",
        *_files("pro", "2.5.0p23", [("20261209", 9), ("20261210", 10), ("20261212", 2)]),
        "check-mk-ultimate-docker-2.5.0p23_20261201.1.tar.gz",
        "check-mk-pro-docker-2.5.0p2_20261201.1.tar.gz",
    ]
    assert sorted(files_to_delete(existing, "pro", "2.5.0p23")) == [
        "check-mk-pro-docker-2.5.0p23_20261209.9-bill-of-materials.json",
        "check-mk-pro-docker-2.5.0p23_20261209.9.tar.gz",
    ]


def test_files_to_delete_orders_numerically() -> None:
    existing = _files("pro", "2.5.0p23", [("20261210", 9), ("20261210", 10), ("20261210", 11)])
    assert sorted(files_to_delete(existing, "pro", "2.5.0p23")) == [
        "check-mk-pro-docker-2.5.0p23_20261210.9-bill-of-materials.json",
        "check-mk-pro-docker-2.5.0p23_20261210.9.tar.gz",
    ]


def test_files_to_delete_includes_hash_files() -> None:
    existing = [
        name
        for build in _files("pro", "2.5.0p23", [("20261209", 9), ("20261210", 1), ("20261211", 1)])
        for name in (build, f"{build}.hash")
    ]
    assert sorted(files_to_delete(existing, "pro", "2.5.0p23")) == [
        "check-mk-pro-docker-2.5.0p23_20261209.9-bill-of-materials.json",
        "check-mk-pro-docker-2.5.0p23_20261209.9-bill-of-materials.json.hash",
        "check-mk-pro-docker-2.5.0p23_20261209.9.tar.gz",
        "check-mk-pro-docker-2.5.0p23_20261209.9.tar.gz.hash",
    ]


def test_files_to_delete_nothing_to_delete() -> None:
    existing = _files("pro", "2.5.0p23", [("20261210", 9), ("20261211", 1)])
    assert not files_to_delete(existing, "pro", "2.5.0p23")


def test_cli_decide_publish(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    published = tmp_path / "published.json"
    rebuilt = tmp_path / "rebuilt.json"
    summary = tmp_path / "summary.json"
    published.write_text(json.dumps(_report(("C1", "libssl3", "CRITICAL"), ("C2", "zlib", "LOW"))))
    rebuilt.write_text(json.dumps(_report(("C2", "zlib", "LOW"))))

    assert (
        main(
            [
                "decide",
                f"--published={published}",
                f"--rebuilt={rebuilt}",
                f"--summary={summary}",
            ]
        )
        == 0
    )

    assert capsys.readouterr().out.splitlines()[-1] == "PUBLISH"
    assert json.loads(summary.read_text()) == {
        "publish": True,
        "reason": "fixes 1 HIGH/CRITICAL",
        "fixed": {"CRITICAL": ["C1 libssl3"]},
    }


def test_cli_decide_skip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    published = tmp_path / "published.json"
    published.write_text(json.dumps(_report(("C2", "zlib", "LOW"))))
    rebuilt = tmp_path / "rebuilt.json"
    rebuilt.write_text(json.dumps(_report()))

    assert (
        main(
            [
                "decide",
                f"--published={published}",
                f"--rebuilt={rebuilt}",
                f"--summary={tmp_path / 'summary.json'}",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.splitlines()[-1] == "SKIP"


@pytest.mark.parametrize("content", ["{}", "[]", '{"Results": [1]}'])
def test_cli_decide_invalid_scan(tmp_path: Path, content: str) -> None:
    published = tmp_path / "published.json"
    published.write_text(content)
    rebuilt = tmp_path / "rebuilt.json"
    rebuilt.write_text(json.dumps(_report()))
    assert (
        main(
            [
                "decide",
                f"--published={published}",
                f"--rebuilt={rebuilt}",
                f"--summary={tmp_path / 'summary.json'}",
            ]
        )
        == 2
    )


def test_cli_tag(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tag", "--version=2.5.0p23", "--date=20261215", "--build=17"]) == 0
    assert capsys.readouterr().out.strip() == "2.5.0p23_20261215.17"


def test_cli_retention(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    existing = _files("pro", "2.5.0p23", [("20261209", 9), ("20261210", 10), ("20261212", 2)])
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(existing) + "\n"))
    assert main(["retention", "--edition=pro", "--version=2.5.0p23", "--keep=2"]) == 0
    assert sorted(capsys.readouterr().out.split()) == [
        "check-mk-pro-docker-2.5.0p23_20261209.9-bill-of-materials.json",
        "check-mk-pro-docker-2.5.0p23_20261209.9.tar.gz",
    ]


def test_bom_symlinks_of_branch() -> None:
    assert bom_symlinks("pro", "2.5.0", "2.5.0p23_20261215.17", latest=False) == {
        "check-mk-pro-docker-2.5.0-latest-bill-of-materials.json": (
            "check-mk-pro-docker-2.5.0p23_20261215.17-bill-of-materials.json"
        ),
    }


def test_bom_symlinks_of_latest_branch() -> None:
    assert bom_symlinks("pro", "2.5.0", "2.5.0p23_20261215.17", latest=True) == {
        "check-mk-pro-docker-2.5.0-latest-bill-of-materials.json": (
            "check-mk-pro-docker-2.5.0p23_20261215.17-bill-of-materials.json"
        ),
        "check-mk-pro-docker-latest-bill-of-materials.json": (
            "check-mk-pro-docker-2.5.0p23_20261215.17-bill-of-materials.json"
        ),
    }


def test_cli_bom_symlinks(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "bom_symlinks",
                "--edition=community",
                "--branch_version=2.5.0",
                "--tag=2.5.0p23_20261215.17",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "check-mk-community-docker-2.5.0-latest-bill-of-materials.json": (
            "check-mk-community-docker-2.5.0p23_20261215.17-bill-of-materials.json"
        ),
    }
