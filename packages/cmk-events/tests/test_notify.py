#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
import os
import subprocess
from pathlib import Path

import pytest

import cmk.events.notify
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.events.notify import (
    build_descendants_map,
    create_notify_host_files,
    ensure_utf8,
    MAX_HOST_DESCENDANTS,
    NotificationHostConfig,
    read_notify_host_file,
)
from cmk.ruleset_matcher.tags import TagGroupID, TagID


@pytest.fixture(name="fake_locale")
def fixture_fake_locale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Directory for a fake `locale` command, which ensure_utf8 finds via PATH"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    # ensure_utf8 changes LANG of the whole process, this restores it afterwards
    monkeypatch.setenv("LANG", os.environ.get("LANG", "C"))
    return bin_dir


_NO_UTF8_LOCALE = [
    pytest.param(["C", "POSIX"], 0, id="no UTF-8 locale"),
    pytest.param([], 1, id="locale command fails"),
]


def _install_locale(bin_dir: Path, *, locales: list[str], exit_code: int = 0) -> None:
    output = "".join(f"{locale}\\n" for locale in locales)
    script = bin_dir / "locale"
    script.write_text(f"#!/bin/sh\nprintf '{output}'\nexit {exit_code}\n")
    script.chmod(0o755)


def _lang_of_child_processes() -> str:
    return subprocess.run(
        ["/bin/sh", "-c", 'printf %s "$LANG"'], capture_output=True, text=True, check=True
    ).stdout


@pytest.mark.parametrize(
    "logger",
    [
        pytest.param(None, id="without logger"),
        pytest.param(logging.getLogger("test"), id="with logger"),
    ],
)
def test_utf8_locale_is_used_for_child_processes(
    fake_locale: Path, logger: logging.Logger | None
) -> None:
    _install_locale(fake_locale, locales=["C", "POSIX", "en_US.utf8"])

    ensure_utf8(logger)

    assert _lang_of_child_processes() == "en_US.utf8"


@pytest.mark.parametrize("locales, exit_code", _NO_UTF8_LOCALE)
def test_missing_utf8_locale_is_an_error_without_logger(
    fake_locale: Path, locales: list[str], exit_code: int
) -> None:
    _install_locale(fake_locale, locales=locales, exit_code=exit_code)

    with pytest.raises(MKGeneralException, match="No UTF-8 encoding found"):
        ensure_utf8()


@pytest.mark.parametrize("locales, exit_code", _NO_UTF8_LOCALE)
def test_missing_utf8_locale_is_logged_with_logger(
    fake_locale: Path, locales: list[str], exit_code: int, caplog: pytest.LogCaptureFixture
) -> None:
    _install_locale(fake_locale, locales=locales, exit_code=exit_code)

    with caplog.at_level(logging.INFO, logger="test"):
        ensure_utf8(logging.getLogger("test"))

    assert "No UTF-8 encoding found" in caplog.text


def test_unknown_host_has_empty_notification_config(tmp_path: Path) -> None:
    assert read_notify_host_file(HostName("unknown"), tmp_path) == NotificationHostConfig(
        host_labels={}, service_labels={}, tags={}
    )


NHC = NotificationHostConfig(
    host_labels={"owe": "owe"},
    service_labels={
        "svc": {"lbl": "blub"},
        "svc2": {},
    },
    tags={
        TagGroupID("criticality"): TagID("prod"),
    },
    descendants=(HostName("childA"), HostName("childB")),
)

NHC_EXPECTED = NotificationHostConfig(
    host_labels={"owe": "owe"},
    service_labels={"svc": {"lbl": "blub"}},
    tags={
        TagGroupID("criticality"): TagID("prod"),
    },
    descendants=(HostName("childA"), HostName("childB")),
)


def test_create_notify_host_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host_name = HostName("horsthost")
    files = create_notify_host_files({host_name: NHC})
    assert files

    test_file = tmp_path / "file"
    test_file.write_bytes(files[host_name])

    monkeypatch.setattr(
        cmk.events.notify,
        "make_notify_host_file_path",
        lambda config_path, host_name: test_file,  # noqa: ARG005
    )
    assert read_notify_host_file(host_name, tmp_path) == NHC_EXPECTED


def test_build_descendants_map_simple_tree() -> None:
    parents = {
        HostName("root"): (),
        HostName("a"): (HostName("root"),),
        HostName("b"): (HostName("root"),),
        HostName("a1"): (HostName("a"),),
    }
    descendants = build_descendants_map(parents)
    assert set(descendants[HostName("root")]) == {
        HostName("a"),
        HostName("b"),
        HostName("a1"),
    }
    # BFS: direct children before grandchildren
    root_descendants = descendants[HostName("root")]
    assert root_descendants.index(HostName("a")) < root_descendants.index(HostName("a1"))
    assert root_descendants.index(HostName("b")) < root_descendants.index(HostName("a1"))
    assert descendants[HostName("a")] == (HostName("a1"),)
    assert descendants[HostName("a1")] == ()


def test_build_descendants_map_diamond_dedupes() -> None:
    # root → {a, b}; a, b → leaf. leaf must appear only once.
    parents = {
        HostName("root"): (),
        HostName("a"): (HostName("root"),),
        HostName("b"): (HostName("root"),),
        HostName("leaf"): (HostName("a"), HostName("b")),
    }
    descendants = build_descendants_map(parents)
    root_desc = list(descendants[HostName("root")])
    assert root_desc.count(HostName("leaf")) == 1


def test_build_descendants_map_handles_cycles() -> None:
    # Pathological cycle a→b→a; resolution must terminate without dupes.
    parents = {
        HostName("a"): (HostName("b"),),
        HostName("b"): (HostName("a"),),
    }
    descendants = build_descendants_map(parents)
    assert descendants[HostName("a")] == (HostName("b"),)
    assert descendants[HostName("b")] == (HostName("a"),)


def test_build_descendants_map_caps_at_max() -> None:
    # Linear chain longer than the cap; first host's list must be truncated.
    chain_length = MAX_HOST_DESCENDANTS + 50
    parents: dict[HostName, tuple[HostName, ...]] = {HostName("h0"): ()}
    for i in range(1, chain_length):
        parents[HostName(f"h{i}")] = (HostName(f"h{i - 1}"),)
    descendants = build_descendants_map(parents)
    assert len(descendants[HostName("h0")]) == MAX_HOST_DESCENDANTS


def test_build_descendants_map_unknown_parent_ignored() -> None:
    # Reference to a host not in the input — should not crash, just no children.
    parents = {
        HostName("orphan"): (HostName("missing"),),
    }
    descendants = build_descendants_map(parents)
    assert descendants[HostName("orphan")] == ()
