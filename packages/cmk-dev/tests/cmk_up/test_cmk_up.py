#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for cwz.cmk_up."""

import asyncio
from pathlib import Path

import pytest
from textual.app import App
from textual.binding import Binding

from cwz import cmk_up

EXAMPLES = Path(__file__).resolve().parents[3] / "doc" / "example-playbooks"


def test_nightly_master_without_checkout_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """No spec and no defines.make: say so instead of matching no version at all."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: None)
    with pytest.raises(cmk_up.PlaybookError, match=r"nightly-master.*spec: \"3\.0\""):
        cmk_up._load_versions({"nightly-master": {"alias": "master"}})  # noqa: SLF001


def test_nightly_master_takes_the_checkout_or_the_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkout's BRANCH_VERSION without a spec; an explicit spec always wins."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: "3.1")
    load = cmk_up._load_versions  # noqa: SLF001
    assert load({"nightly-master": {}})["nightly-master"].spec == "3.1"
    pinned = load({"nightly-master": {"spec": "3.0"}})
    assert pinned["nightly-master"].spec == "3.0"


def test_version_prints_and_quits(capsys: pytest.CaptureFixture[str]) -> None:
    """--version exits 0 after printing the package version."""
    with pytest.raises(SystemExit) as exit_info:
        cmk_up.parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith(f"cmk-up (cmk-werk-zeug) {cmk_up.package_version()}")


@pytest.mark.parametrize(("key", "expected"), [("ctrl+c", [None]), ("ctrl+shift+c", [])])
def test_password_dialog_quits_on_ctrl_c_only(key: str, expected: list[str | None]) -> None:
    """Ctrl-C leaves; Ctrl+Shift+C is the terminal's copy and must not."""

    class Host(App[None]):
        BINDINGS = cmk_up.CmkUpApp.BINDINGS

    async def scenario() -> list[str | None]:
        answers: list[str | None] = []
        app = Host()
        async with app.run_test() as pilot:
            app.push_screen(cmk_up.PasswordScreen(0), callback=answers.append)
            await pilot.pause()
            await pilot.press(key)
            await pilot.pause()
        return answers

    assert asyncio.run(scenario()) == expected


def test_every_key_says_what_it_runs() -> None:
    """The help panel shows binding tooltips: none of cmk-up's keys may lack one."""
    bindings = [
        binding
        for screen in (
            cmk_up.CmkUpApp,
            cmk_up.PasswordScreen,
            cmk_up.PauseScreen,
            cmk_up.ProblemScreen,
        )
        for binding in screen.BINDINGS
        if isinstance(binding, Binding)
    ]
    assert bindings
    assert [binding.key for binding in bindings if not binding.tooltip] == []


@pytest.mark.parametrize("action", [act for act, _ in cmk_up.SITE_ACTIONS])
def test_site_action_help_shows_the_command_that_runs(action: str) -> None:
    """The help text is built from the argv the button runs, so it cannot drift."""
    prefix = ["sudo", "-n"]
    text = cmk_up.site_action_help("v300", action, prefix, None)
    assert cmk_up.help_command([*prefix, *cmk_up.site_command("v300", action)]) in text


def test_site_window_tooltips_and_palette(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every control of a site window has a tooltip; Ctrl-P finds a site command."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version: (Path("/co"), ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> tuple[list[str], list[str]]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", ["sudo", "-n"])  # noqa: SLF001
            await pilot.pause()
            await pilot.pause()
            bare = [
                f"{type(widget).__name__}#{widget.id}"
                for widget in app.query("Button, Checkbox, Input, .site-log, .site-link")
                if not widget.tooltip and widget not in app._cu_title_tips  # noqa: SLF001
            ]
            hits = [
                str(hit.text) async for hit in cmk_up.CmkUpCommands(app.screen).search("cmk -R")
            ]
        return bare, hits

    bare, hits = asyncio.run(scenario())
    assert bare == []
    assert "v300: cmk -R" in hits


def _app(monkeypatch: pytest.MonkeyPatch) -> cmk_up.CmkUpApp:
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)
    return cmk_up.CmkUpApp(opts)


def test_warn_problems_shows_only_what_is_new() -> None:
    """Each call warns about the failures since the last one, long lists cut short."""

    class FakeLog:
        def __init__(self) -> None:
            self.shown: list[tuple[str, list[str]]] = []

        def problem(self, title: str, lines: list[str], _implications: str) -> None:
            self.shown.append((title, lines))

    log, warned = FakeLog(), [0, 0]
    rows = [cmk_up.Row("", "v300", "host", f"h{i}", "failed") for i in range(3)]
    cmk_up.warn_problems(log, rows, [], warned)  # type: ignore[arg-type]
    rows += [cmk_up.Row("", "v300", "host", f"h{i}", "failed") for i in range(3, 20)]
    cmk_up.warn_problems(log, rows, ["x mismatch"], warned)  # type: ignore[arg-type]
    cmk_up.warn_problems(log, rows, ["x mismatch"], warned)  # type: ignore[arg-type]
    assert [title for title, _ in log.shown] == [
        "3 step(s) failed",
        "17 step(s) failed",
        "verification failed: 1 mismatch(es)",
    ]
    second = log.shown[1][1]
    assert second[0].startswith("v300: host h3")
    assert second[-1] == f"... and {17 - cmk_up.PROBLEM_LINES} more in the log"
    assert len(second) == cmk_up.PROBLEM_LINES + 1


def test_problem_dialogs_come_before_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enter closes each warning, then the pause dialog shows, then Enter continues."""
    app = _app(monkeypatch)

    async def scenario() -> list[str]:
        seen = []
        async with app.run_test() as pilot:
            await pilot.pause()
            app.show_problem("first", ["a"], "bad")
            app.show_problem("second", ["b"], "worse")
            app.begin_pause("continue?")
            for _ in range(3):
                await pilot.pause()
                seen.append(type(app.screen).__name__)
                await pilot.press("enter")
            await pilot.pause()
            seen.append(type(app.screen).__name__)
        return seen

    assert asyncio.run(scenario()) == ["ProblemScreen", "ProblemScreen", "PauseScreen", "Screen"]


def test_frame_tooltip_only_on_its_title_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Status box explains itself on its title row, not over its content."""
    app = _app(monkeypatch)

    async def scenario() -> tuple[bool, bool]:
        async with app.run_test(size=(180, 50), tooltips=True) as pilot:
            await pilot.pause()
            frame = app._cu_status_box  # noqa: SLF001
            region = frame.region
            await pilot.hover(offset=(region.x + 3, region.y))
            on_title = frame.tooltip is not None
            await pilot.hover(offset=(region.x + 3, region.y + 3))
            return on_title, frame.tooltip is not None

    assert asyncio.run(scenario()) == (True, False)


def test_resolve_takes_a_name_a_path_or_the_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dump or walk is looked up, read from a path, or written out in the playbook."""
    monkeypatch.setattr(cmk_up, "zeug_root", lambda _base: None)
    (tmp_path / "linux-ps").write_text("<<<ps>>>\n")
    resolve = cmk_up._resolve  # noqa: SLF001
    assert resolve("linux-ps", tmp_path, "agent_dump") == tmp_path / "linux-ps"
    assert resolve("./linux-ps", tmp_path, "agent_dump") == tmp_path / "linux-ps"
    assert resolve("<<<uptime>>>\n42 7\n", tmp_path, "agent_dump") == b"<<<uptime>>>\n42 7\n"
    assert resolve(b"\xff\x00", tmp_path, "snmp_walk") == b"\xff\x00"
    with pytest.raises(cmk_up.PlaybookError, match="file not found"):
        resolve("./missing", tmp_path, "agent_dump")
