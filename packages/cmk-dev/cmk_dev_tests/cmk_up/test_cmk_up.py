#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="unused-awaitable"

"""Tests for cmk_up.cli."""

import argparse
import asyncio
import importlib.util
import json
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, NoReturn

import cmk_dev_site.cmk_dev_install as dev_install
import pytest
import requests
from cmk_up import cli as cmk_up
from cmk_up import frame
from rich.style import Style
from textual import events
from textual.app import App
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    DirectoryTree,
    HelpPanel,
    Input,
    Label,
    RadioButton,
    RadioSet,
    RichLog,
    SelectionList,
    Static,
    TabbedContent,
    TabPane,
)
from trickkiste import tui_widgets as trickkiste_widgets
from trickkiste.base_tui_app import LockingRichLog

CMK_DEV = Path(__file__).resolve().parents[2]
EXAMPLES = CMK_DEV / "cmk_up" / "example-playbooks"


def test_nightly_master_without_checkout_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """No spec and no defines.make: say so instead of matching no version at all."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: None)
    with pytest.raises(cmk_up.PlaybookError, match=r"nightly-master.*spec: \"3\.0\""):
        cmk_up._load_versions({"nightly-master": {"alias": "master"}})


def test_nightly_master_takes_the_checkout_or_the_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkout's BRANCH_VERSION without a spec; an explicit spec always wins."""
    monkeypatch.setattr(cmk_up, "_branch_version", lambda: "3.1")
    load = cmk_up._load_versions
    assert load({"nightly-master": {}})["nightly-master"].spec == "3.1"
    pinned = load({"nightly-master": {"spec": "3.0"}})
    assert pinned["nightly-master"].spec == "3.0"


def test_version_prints_and_quits(capsys: pytest.CaptureFixture[str]) -> None:
    """--version exits 0 after printing the package version."""
    with pytest.raises(SystemExit) as exit_info:
        cmk_up.parse_args(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith(f"cmk-up {cmk_up.package_version()}")


def test_version_info_names_what_runs(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """--version-info: one line each, cmk-dev-site where this process imports it from,
    no cmk-dev-deploy outside a checkout."""
    monkeypatch.chdir(tmp_path)
    assert cmk_up.main(["--version-info"]) == 0
    lines = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
    assert list(lines) == ["cmk-up", "cmk-dev-site", "cmk-dev-deploy", "zeug_cmk", "python"]
    assert lines["cmk-dev-site"].endswith(str(Path(dev_install.__file__).parent))
    assert lines["cmk-dev-deploy"].endswith(f"none in {tmp_path}")


def test_status_bar_shows_the_version_and_what_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The status bar names the version as --version does, its tooltip what
    --version-info lists."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> tuple[str, str]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            label = app.query_one("#status-tool", Label)
            return str(label.render()), str(label.tooltip)

    text, tip = asyncio.run(scenario())
    assert text.endswith(f"cmk-up {cmk_up.cmk_up_version()}")
    assert [line.split()[0] for line in tip.splitlines()[::2]] == [
        "cmk-up",
        "cmk-dev-site",
        "cmk-dev-deploy",
        "zeug_cmk",
        "python",
    ]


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


def test_a_long_question_wraps_inside_the_dialog() -> None:
    """The keep/revert and offline questions run over 80 columns: none may be cut off."""
    question = "a long question " * 20

    async def scenario() -> tuple[int, int, int]:
        app: App[None] = App()
        async with app.run_test(size=(100, 30)) as pilot:
            app.push_screen(cmk_up.AskScreen("title", question))
            await pilot.pause()
            label = app.screen.query(Label).last()
            return label.size.width, label.size.height, app.screen.query_one(Vertical).size.width

    width, height, dialog = asyncio.run(scenario())
    assert width <= dialog and height > 1


def test_every_key_says_what_it_runs() -> None:
    """The help panel shows binding tooltips: none of cmk-up's keys may lack one."""
    bindings = [
        binding
        for screen in (
            cmk_up.CmkUpApp,
            cmk_up.PasswordScreen,
            cmk_up.PauseScreen,
            cmk_up.AskScreen,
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


def test_the_deploy_row_and_the_activity_say_when_it_deploys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one-shot deploy and a watch cycle spin, watching is dim, the end clears it."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (Path("/co"), ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)
    lines = [
        "$ ~/co/.venv/bin/python3 scripts/cmk-dev-deploy.py --site v300 -v --full",
        "  deployed: python",
        "$ ~/co/.venv/bin/python3 scripts/cmk-dev-deploy.py --site v300 -v --watch",
        "Watching for changes... (site: v300, Ctrl-C to stop)",
        "[10:12:03] Deploy cycle #2",
        "Watching for changes... (Ctrl-C to stop)",
        f"{cmk_up.WATCHER_ENDED} (rc=0)",
    ]

    async def scenario() -> list[tuple[str, str, bool]]:
        app = cmk_up.CmkUpApp(opts)
        seen = []
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            label = app.query_one("#deploy-state-v300", Label)
            for line in lines:
                app._cu_tail_line("v300", "deploy", line)
                app._cu_refresh_activity()
                seen.append(
                    (
                        str(label.render()),
                        app._cu_sites["v300"].deploy_state,
                        "v300: deploying" in app._cu_activity,
                    )
                )
        return seen

    seen = asyncio.run(scenario())
    assert [state for _, state, _ in seen] == [
        "deploying",
        "deploying",
        "watching",
        "watching",
        "deploying cycle #2",
        "watching",
        "",
    ]
    assert [busy for *_, busy in seen] == [True, True, False, False, True, False, False]
    assert seen[4][0] == "deploying cycle #2"
    assert seen[3][0] == "watching"
    assert seen[-1][0] == cmk_up.NOT_DEPLOYING


def test_a_finished_deploy_flashes_and_rings(monkeypatch: pytest.MonkeyPatch) -> None:
    """deploying -> watching, or an end with rc 0: the row lights up, the tab blinks, a bell;
    a failed end does not."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (Path("/co"), ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml")])
    opts.playbook = Path(opts.playbook)
    opts.alert = True
    monkeypatch.setattr(cmk_up, "alert", lambda *_a, **_k: None)

    async def scenario() -> list[tuple[bool, int]]:
        app = cmk_up.CmkUpApp(opts)
        bells: list[None] = []
        monkeypatch.setattr(app, "bell", lambda: bells.append(None))
        seen = []
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            row = app.query_one("#deploy-state-v300", Label)
            bells.clear()  # whatever rang before the deploy
            for line in (
                "[10:12:03] Deploy cycle #2",
                "Watching for changes... (Ctrl-C to stop)",
            ):
                app._cu_tail_line("v300", "deploy", line)
                seen.append((row.has_class("-flash"), len(bells)))
            await pilot.pause(cmk_up.DEPLOY_FLASH + 0.3)
            seen.append((row.has_class("-flash"), len(bells)))
        return seen

    assert asyncio.run(scenario()) == [(False, 0), (True, 1), (False, 1)]


@pytest.mark.parametrize(
    ("watcher", "flashes"),
    [
        ({"failed": False, "stopped": False}, True),  # a one-shot deploy, through with 0
        ({"failed": True, "stopped": False}, False),
        ({"failed": False, "stopped": True}, False),  # stop deploy / redeploy pressed
        (None, False),  # the site went down: the watcher was dropped first
    ],
)
def test_only_a_deploy_that_went_through_flashes_at_its_end(
    monkeypatch: pytest.MonkeyPatch,
    watcher: dict[str, bool] | None,
    flashes: bool,
) -> None:
    """The end of cmk-dev-deploy flashes only when it ended on its own and with 0."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (Path("/co"), ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> bool:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            window = app._cu_sites["v300"]
            app._cu_tail_line("v300", "deploy", "$ ~/co/.venv/bin/python3 x.py --site v300 -v")
            window.watcher = (
                None
                if watcher is None
                else cast("cmk_up.Watcher", SimpleNamespace(ended=True, **watcher))
            )
            app._cu_tail_line("v300", "deploy", f"{cmk_up.WATCHER_ENDED} (rc=0)")
            return app.query_one("#deploy-state-v300", Label).has_class("-flash")

    assert asyncio.run(scenario()) is flashes


def test_tabs_count_findings_and_site_log_problems(monkeypatch: pytest.MonkeyPatch) -> None:
    """findings (n); a site tab counts its log's warnings and errors, bold; clear resets."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (None, "no"))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> list[object]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            tabs = app.query_one("#tabs", TabbedContent)
            app._cu_complaint("one", next(iter(cmk_up.COMPLAINT_KINDS)))
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            seen: list[object] = [
                str(tabs.get_tab("complaints").label),
                str(tabs.get_tab("site-v300").label),
            ]
            for source, line in (
                ("web", "2026-11-03 14:00:00,123 [40] [cmk.web 42] boom"),
                ("cmc", "2026-11-03 14:00:00 [4] [core 1] slow"),
                ("deploy", "error: not counted"),
            ):
                app._cu_tail_line("v300", source, line)
            label = tabs.get_tab("site-v300").label
            seen += [str(label), "bold" in repr(label.spans)]
            app._cu_site_action("v300", "clear_log")
            seen.append(str(tabs.get_tab("site-v300").label))
            colour = {"bright_blue": "blue", "#f5f5dc": "beige", "red": "red"}
            for action, ok in (
                ("restart", True),
                ("stop", True),
                ("start", False),
                ("start", True),
                ("restart", False),
                ("stop", True),
            ):
                app._cu_site_done("v300", action, ok=ok)
                label = tabs.get_tab("site-v300").label
                seen.append(
                    (str(label), next(n for c, n in colour.items() if c in repr(label.spans)))
                )
        return seen

    assert asyncio.run(scenario()) == [
        "findings (1)",
        "v300",
        "v300 (1w/1e)",
        True,
        "v300",
        ("v300", "blue"),
        ("v300 (down)", "beige"),
        ("v300 (start failed)", "red"),
        ("v300", "blue"),
        ("v300 (start failed)", "red"),
        ("v300 (down)", "beige"),
    ]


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
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (Path("/co"), ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> tuple[list[str], list[str]]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            await pilot.pause()
            bare = [
                f"{type(widget).__name__}#{widget.id}"
                for widget in app.query("Button, Checkbox, Input, .site-log, .site-link")
                if not widget.tooltip and widget not in app._cu_title_tips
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


def test_feedback_button_top_right_opens_the_ways_to_reach_us(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The button sits in the header's right end, the clock left of it, also after a resize
    behind its dialog; the dialog shows the Slack links by their names, a click on each opens it."""

    async def scenario() -> tuple[int, int, list[str], list[str], bool, bool]:
        app = _app(monkeypatch)
        opened: list[str] = []
        monkeypatch.setattr(app, "open_url", lambda url, **_kw: opened.append(url))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            button = app.query_one("#feedback")
            await pilot.click("#feedback")
            await pilot.pause()
            dialog = app.screen
            ways = list(dialog.query(Label))[1:]
            shown = [str(way.render()).splitlines()[-1] for way in ways]
            for way in ways:  # the link is the last line
                await pilot.click(way, offset=(2, way.size.height - 1))
                await pilot.pause()
            await pilot.resize_terminal(90, 40)  # behind the dialog
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            clock = app.query_one("HeaderClock").region
            hint = app.query_one("#feedback-hint").region
            return (
                button.region.y,
                button.region.right,
                shown,
                opened,
                isinstance(dialog, trickkiste_widgets.FeedbackScreen) and app.screen is not dialog,
                clock.y == 0 and clock.width > 0 and clock.right <= hint.x < button.region.x,
            )

    y, right, shown, opened, closed, clock_left_of_button = asyncio.run(scenario())
    assert y == 0
    assert 88 <= right <= 90
    assert closed
    assert clock_left_of_button
    assert shown == ["#cmk-up", frame.FEEDBACK_GERRIT, "@Frans"]
    assert opened == [
        cmk_up.FEEDBACK_SLACK_CHANNEL,
        frame.FEEDBACK_GERRIT,
        frame.FEEDBACK_SLACK_FRANS,
    ]


def test_the_help_hint_left_of_feedback_opens_the_help_panel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[h] or [?] for help: what it says, and a click on it does what h does."""

    async def scenario() -> tuple[str, bool]:
        app = _app(monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            hint = app.query_one("#feedback-hint", Label)
            await pilot.click(hint, offset=(1, 0))
            await pilot.pause()
            return str(hint.render()), bool(app.screen.query(HelpPanel))

    assert asyncio.run(scenario()) == ("[h] or [?] for help", True)


def test_warn_problems_shows_only_what_is_new() -> None:
    """Each call warns about the failures since the last one, long lists cut short."""

    class FakeLog:
        def __init__(self) -> None:
            self.shown: list[tuple[str, list[str]]] = []

        def problem(self, title: str, lines: list[str], _implications: str) -> None:
            self.shown.append((title, lines))

    log, warned = FakeLog(), [0, 0, 0]
    rows = [cmk_up.Row("", "v300", "host", f"h{i}", "failed") for i in range(3)]
    cmk_up.warn_problems(log, rows, [], warned)  # type: ignore[arg-type]
    rows += [cmk_up.Row("", "v300", "host", f"h{i}", "failed") for i in range(3, 20)]
    rows += [cmk_up.Row("", "v300", "rule", "r", "skipped", f"{cmk_up.STALE_NOTE} (x)")]
    rows += [cmk_up.Row("", "v300", "rule", "s", "skipped", "already correct")]
    cmk_up.warn_problems(log, rows, ["x mismatch"], warned)  # type: ignore[arg-type]
    cmk_up.warn_problems(log, rows, ["x mismatch"], warned)  # type: ignore[arg-type]
    assert [title for title, _ in log.shown] == [
        "3 step(s) failed",
        "1 existing object(s) left as they are, but they differ",
        "17 step(s) failed",
        "verification failed: 1 mismatch(es)",
    ]
    second = log.shown[2][1]
    assert second[0].startswith("v300: host h3")
    assert second[-1] == f"... and {17 - cmk_up.PROBLEM_LINES} more in the log"
    assert len(second) == cmk_up.PROBLEM_LINES + 1


def test_stale_rules_tell_a_correct_rule_from_a_moved_or_changed_one() -> None:
    """Folder spelling and dict key order do not count; another folder or value does."""
    runner = object.__new__(cmk_up.SiteRunner)
    entries: list[dict[str, object]] = []
    setattr(runner, "rule_entries", lambda _ruleset: entries)

    def rule(folder: str, value_raw: str) -> dict[str, object]:
        return {
            "extensions": {
                "folder": folder,
                "value_raw": value_raw,
                "properties": {"description": "cmk-up:h:custom:Svc"},
            }
        }

    stale = runner._stale_rules
    entries[:] = [rule("~a~b", "{'b': 2, 'a': 1}")]
    assert stale("custom_checks", "cmk-up:h:custom", "/a/b", [{"a": 1, "b": 2}]) == ""
    entries[:] = [rule("/relations", "{'a': 1, 'b': 2}")]
    assert "in folder /relations" in stale(
        "custom_checks", "cmk-up:h:custom", "/a/b", [{"a": 1, "b": 2}]
    )
    entries[:] = [rule("/a/b", '"echo old"')]
    assert stale("custom_checks", "cmk-up:h:custom", "/a/b", ["echo new"]) == "another value"


def test_verify_hosts_takes_a_default_tag_as_set() -> None:
    """A host found on the site without tag_agent still has the default cmk-agent."""
    (spec,) = cmk_up.load_playbook(EXAMPLES / "01-minimal.yaml", {}).phases[0].specs
    seen: list[dict[str, str]] = []

    def entry(effective: dict[str, str]) -> SimpleNamespace:
        host = {"folder": "/cmk-up", "attributes": {"ipaddress": "127.0.0.1"}}
        value = [{"id": "v300", "extensions": {**host, "effective_attributes": effective}}]
        # astrein: disable=http-status-literal
        return SimpleNamespace(status_code=200, json=lambda: {"value": value})

    def verify(effective: dict[str, str]) -> list[str]:
        def request(*_args: object, params: dict[str, str]) -> SimpleNamespace:
            seen.append(params)
            return entry(effective)

        runner = object.__new__(cmk_up.SiteRunner)
        runner.spec = spec
        runner.api = SimpleNamespace(request=request, expect=lambda resp, *_a: resp)  # type: ignore[assignment]
        setattr(runner, "record", lambda *_a, **_k: None)
        return runner.verify_hosts()

    assert verify({"ipaddress": "127.0.0.1", "tag_agent": "cmk-agent"}) == []
    assert seen[0]["effective_attributes"] == "true"
    assert verify({"ipaddress": "127.0.0.1", "tag_agent": "no-agent"}) == [
        "host v300: tag_agent: expected 'cmk-agent', got 'no-agent'"
    ]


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
            frame = app._cu_status_box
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
    resolve = cmk_up._resolve
    assert resolve("linux-ps", tmp_path, "agent_dump") == tmp_path / "linux-ps"
    assert resolve("./linux-ps", tmp_path, "agent_dump") == tmp_path / "linux-ps"
    assert resolve("<<<uptime>>>\n42 7\n", tmp_path, "agent_dump") == b"<<<uptime>>>\n42 7\n"
    assert resolve(b"\xff\x00", tmp_path, "snmp_walk") == b"\xff\x00"
    with pytest.raises(cmk_up.PlaybookError, match="file not found"):
        resolve("./missing", tmp_path, "agent_dump")


def _hosts(**relations: list[dict[str, str]]) -> list[cmk_up.Host]:
    return [
        cmk_up.Host(
            name=name,
            folder="/",
            transport="inline",
            relations=cmk_up._parse_relations(name, rels),
        )
        for name, rels in relations.items()
    ]


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ([{"host": "b", "direction": "up"}], "direction must be one of parent, child"),
        ([{"host": "a", "direction": "parent"}], "cannot be related to itself"),
        ([{"host": "b", "direction": "parent", "kind": "power"}], "kind must be 'management'"),
        ([{"host": "b", "direction": "parent", "expect": "maybe"}], "expect must be one of"),
        (
            [{"host": "b", "direction": "parent"}, {"host": "b", "direction": "child"}],
            "listed as both parent and child",
        ),
        ([{"direction": "parent"}], "'host' is required"),
        ({"host": "b"}, "a list of"),
    ],
)
def test_relations_the_discovery_cannot_store_are_refused_at_load(raw: object, error: str) -> None:
    """What no scan can propose is a playbook error, not a surprise after the run."""
    with pytest.raises(cmk_up.PlaybookError, match=error):
        cmk_up._parse_relations("a", raw)


def test_relation_claims_fold_both_ends_and_keep_opposite_claims() -> None:
    """Board -> OS host once per pair; A board of B and B board of A stay two claims."""
    hosts = _hosts(
        ilo=[{"host": "srv", "direction": "parent"}],
        srv=[{"host": "ilo", "direction": "child"}],
        a=[{"host": "b", "direction": "parent", "expect": "refused"}],
        b=[{"host": "a", "direction": "parent", "expect": "refused"}],
    )
    assert [c.ident for c in cmk_up.relation_claims(hosts)] == ["ilo -> srv", "a -> b", "b -> a"]
    with pytest.raises(cmk_up.PlaybookError, match="different 'expect'"):
        cmk_up.relation_claims(
            _hosts(
                ilo=[{"host": "srv", "direction": "parent"}],
                srv=[{"host": "ilo", "direction": "child", "expect": "refused"}],
            )
        )


def test_relation_rounds_put_a_host_in_one_group_per_round() -> None:
    """One board for many hosts shares a round; a host in two relations needs a second."""
    claim = cmk_up.Claim
    rounds = cmk_up.relation_rounds(
        [
            claim("bmc", "blade-1", "stored"),
            claim("bmc", "blade-2", "stored"),
            claim("a", "b", "refused"),
            claim("b", "a", "refused"),
            claim("ilo-a", "srv", "stored"),
            claim("ilo-b", "srv", "stored"),
        ]
    )
    assert rounds == [
        {"bmc": ["blade-1", "blade-2"], "a": ["b"], "ilo-a": ["srv"]},
        {"b": ["a"], "ilo-b": ["srv"]},
    ]
    big = cmk_up.relation_rounds([claim("bmc", f"blade-{i}", "stored") for i in range(25)])
    assert [len(rnd["bmc"]) for rnd in big] == [19, 6]  # a group holds 20 hosts at most


def test_relation_labels_mark_the_board_and_pair_the_group() -> None:
    """The board carries the pair and the board label, its OS hosts the pair label only."""
    labels = cmk_up.relation_labels([{"bmc": ["blade-1"]}, {"x": ["bmc"]}])
    assert labels == {
        "bmc": {
            "cmk-up/relation-pair-0": "bmc",
            "cmk-up/relation-board-0": "yes",
            "cmk-up/relation-pair-1": "x",
        },
        "blade-1": {"cmk-up/relation-pair-0": "bmc"},
        "x": {"cmk-up/relation-pair-1": "x", "cmk-up/relation-board-1": "yes"},
    }
    assert [f["id"] for f in cmk_up.relation_findings([{}, {}])] == ["cmk-up-0", "cmk-up-1"]


@pytest.mark.parametrize(
    ("expect", "row", "in_conflict", "failed", "action"),
    [
        ("stored", {"outcome": "link"}, False, set(), "created"),
        ("stored", {"outcome": "already_linked"}, False, set(), "kept"),
        ("stored", {"outcome": "link"}, False, {"b|management|o"}, "failed"),
        ("stored", {"outcome": "stored_otherwise", "detail": "x"}, False, set(), "failed"),
        ("stored", None, False, set(), "failed"),
        ("refused", None, True, set(), "refused"),
        ("refused", {"outcome": "stored_otherwise", "detail": "x"}, False, set(), "refused"),
        ("refused", {"outcome": "not_writable", "detail": "locked"}, False, set(), "refused"),
        ("refused", {"outcome": "link"}, False, set(), "failed"),
        ("stored", {"outcome": "some_new_outcome"}, False, set(), "failed"),
    ],
)
def test_relation_outcome(
    expect: str,
    row: dict[str, str] | None,
    in_conflict: bool,
    failed: set[str],
    action: str,
) -> None:
    """A declared relation's row: stored, already so, refused as expected, or a failure."""
    got, _note = cmk_up.relation_outcome(
        cmk_up.Claim("b", "o", expect), row, in_conflict=in_conflict, failed=failed
    )
    assert got == action


def test_relations_example_labels_its_hosts() -> None:
    """11-relations loads, and only the hosts in relations carry the discovery's labels."""
    playbook = cmk_up.load_playbook(EXAMPLES / "11-relations.yaml", {})
    hosts = {h.name: h for h in playbook.phases[0].specs[0].real_hosts}
    assert hosts["srv-01-ilo"].attributes["labels"] == {
        "cmk-up/relation-pair-0": "srv-01-ilo",
        "cmk-up/relation-board-0": "yes",
    }
    declared = 11  # srv-03 is declared on both ends and counts once
    assert len(cmk_up.relation_claims(list(hosts.values()))) == declared
    with pytest.raises(cmk_up.PlaybookError, match="no plain hosts of this site"):
        cmk_up._link_relations("s", _hosts(a=[{"host": "gone", "direction": "parent"}]))


def test_partner_day_example_groups_board_b_with_its_nodes_and_leaves_relations_out() -> None:
    """The partner day example groups chassis-b-cmc with its nodes; relations are added by hand."""
    playbook = cmk_up.load_playbook(EXAMPLES / "partner-day-2026-views-and-relations.yaml", {})
    (spec,) = playbook.phases[0].specs
    assert set(spec.host_groups) == {f"managed-by-chassis-{c}-cmc" for c in "abc"}
    members = {rule["value"]: rule["conditions"]["host_name"]["match_on"] for rule in spec.rules}
    assert members["managed-by-chassis-b-cmc"] == [
        "chassis-b-cmc",
        "chassis-b-node1",
        "chassis-b-node2",
        "chassis-b-node3",
        "chassis-b-node4",
    ]
    assert not cmk_up.relation_claims(spec.real_hosts)


def test_include_example_takes_09_without_its_disabled_host() -> None:
    """12-include gets 09's hosts and defaults, minus the one it disables."""
    included_timeout = 300
    (spec,) = cmk_up.load_playbook(EXAMPLES / "12-include.yaml", {}).phases[0].specs
    assert [h.name for h in spec.hosts] == ["custom", "heartbeat", "extra"]
    assert spec.verify_timeout == included_timeout


def test_stdin_that_is_no_utf8_is_a_playbook_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undecodable input says so instead of a traceback."""

    class Broken:
        def isatty(self) -> bool:
            return False

        def read(self) -> str:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(sys, "stdin", Broken())
    with pytest.raises(cmk_up.PlaybookError, match="cannot read the playbook from stdin"):
        cmk_up.read_stdin_playbook()


def test_a_playbook_from_stdin_takes_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`cmk-up -`: the text as read, relative dump paths from where cmk-up was started."""
    (tmp_path / "box.agent_output").write_text("<<<uptime>>>\n1 1\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cmk_up.SETTINGS,
        "stdin_playbook",
        "sites:\n  v300:\n    hosts:\n      box: {agent_dump: ./box.agent_output}\n",
    )
    playbook = cmk_up.load_playbook(cmk_up.STDIN, {})
    assert playbook.phases[0].specs[0].hosts[0].agent_dump == tmp_path / "box.agent_output"


def _playbook(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_merged_playbooks_take_shared_files_empty_sites_and_named_lists(tmp_path: Path) -> None:
    """A defaults-only file goes with phases, `v300:` merges as {}, named lists merge by name."""
    shared = _playbook(tmp_path / "shared.yaml", "defaults: {on_conflict: overwrite}\n")
    phased = _playbook(tmp_path / "p.yaml", "phases: [{name: x, sites: {v300: }}]\n")
    assert cmk_up.merged_playbooks([shared, phased])["defaults"] == {"on_conflict": "overwrite"}
    first = _playbook(
        tmp_path / "a.yaml",
        "sites:\n  v300:\n    hosts: [{name: web, folder: /a}]\n    users: [{name: red}]\n",
    )
    second = _playbook(
        tmp_path / "b.yaml",
        "sites:\n  v300:\n    hosts: [{name: db, folder: /b}]\n  v301:\n",
    )
    empty = _playbook(tmp_path / "c.yaml", "sites:\n  v300:\n")
    merged = cmk_up.merged_playbooks([first, second, empty])
    assert merged["sites"]["v300"]["hosts"] == {"web": {"folder": "/a"}, "db": {"folder": "/b"}}
    assert merged["sites"]["v300"]["users"] == {"red": {}}


def test_merged_playbooks_merge_mappings_and_phases_by_name(tmp_path: Path) -> None:
    """Two playbooks as one: new keys join, phases of the same name merge, order kept."""
    first = _playbook(
        tmp_path / "a.yaml",
        "phases:\n  - {name: build, sites: {v300: {hosts: {a: {}}}}}\n",
    )
    second = _playbook(
        tmp_path / "b.yaml",
        "phases:\n  - {name: break, sites: {v300: {}}}\n"
        "  - {name: build, sites: {v300: {hosts: {b: {}}}}}\n",
    )
    merged = cmk_up.merged_playbooks([first, second])
    assert [phase["name"] for phase in merged["phases"]] == ["build", "break"]
    assert set(merged["phases"][0]["sites"]["v300"]["hosts"]) == {"a", "b"}


def test_merged_playbooks_list_every_conflict(tmp_path: Path) -> None:
    """A place with two different values is a conflict, lists included; nothing merges then."""
    first = _playbook(
        tmp_path / "a.yaml",
        "defaults: {seed: 1}\nsites: {v300: {hosts: {h: {services: [{name: X, state: OK}]}}}}\n",
    )
    second = _playbook(
        tmp_path / "b.yaml",
        "defaults: {seed: 2}\nsites: {v300: {hosts: {h: {services: [{name: X, state: CRIT}]}}}}\n",
    )
    with pytest.raises(cmk_up.PlaybookError, match="2 conflict") as caught:
        cmk_up.merged_playbooks([first, second])
    assert "defaults.seed" in str(caught.value)
    assert "sites.v300.hosts.h.services" in str(caught.value)
    phased = _playbook(tmp_path / "c.yaml", "phases: [{name: x, sites: {v300: {}}}]\n")
    with pytest.raises(cmk_up.PlaybookError, match="one kind for all"):
        cmk_up.merged_playbooks([first, phased])


def test_merged_playbooks_keep_each_imports_own_directory(tmp_path: Path) -> None:
    """A relative import starts at its own playbook, whichever came first."""
    first = _playbook(tmp_path / "one" / "a.yaml", "sites: {v300: {}}\n")
    second = _playbook(
        tmp_path / "two" / "b.yaml", "imports: {hg: ./hostgen.py}\nsites: {v300: {}}\n"
    )
    merged = cmk_up.merged_playbooks([first, second])
    assert merged["imports"] == {"hg": str(tmp_path / "two" / "hostgen.py")}


def test_disabled_entries_are_left_out(tmp_path: Path) -> None:
    """A disabled version, site or host is not there; every host disabled means no hosts."""
    playbook = cmk_up.load_playbook(
        _playbook(
            tmp_path / "a.yaml",
            "versions: {'2.4': {disabled: true}, '3.0': {}}\n"
            "sites:\n"
            "  v300: {hosts: {a: {}, b: {disabled: true}}}\n"
            "  v301: {version: '3.0', hosts: {c: {disabled: true}}}\n"
            "  v240: {disabled: true}\n",
        ),
        {},
    )
    assert list(playbook.versions) == ["3.0"]
    assert {s.name: [h.name for h in s.hosts] for s in playbook.phases[0].specs} == {
        "v300": ["a"],
        "v301": [],
    }


def test_a_later_playbook_disables_an_earlier_entry(tmp_path: Path) -> None:
    """Merged playbooks: `disabled: true` in the second drops the first one's host."""
    first = _playbook(tmp_path / "a.yaml", "sites: {v300: {hosts: {a: {}, b: {}}}}\n")
    second = _playbook(tmp_path / "b.yaml", "sites: {v300: {hosts: {b: {disabled: true}}}}\n")
    (spec,) = cmk_up.load_playbook(first, {}, also=[second]).phases[0].specs
    assert [h.name for h in spec.hosts] == ["a"]


def test_disabled_must_be_a_bool(tmp_path: Path) -> None:
    """`disabled: "yes"` is refused instead of read as true."""
    path = _playbook(tmp_path / "a.yaml", "sites: {v300: {disabled: 'yes'}}\n")
    with pytest.raises(cmk_up.PlaybookError, match="'v300': disabled must be true or false"):
        cmk_up.load_playbook(path, {})


def test_includes_nest_relative_to_their_file_and_are_read_once(tmp_path: Path) -> None:
    """Depth first in front of the includer, each file once, `include:` itself dropped."""
    _playbook(tmp_path / "lib" / "base.yaml", "defaults: {seed: 1}\n")
    _playbook(
        tmp_path / "lib" / "hosts.yaml",
        "include: base.yaml\nsites: {v300: {hosts: {a: {}}}}\n",
    )
    top = _playbook(
        tmp_path / "top.yaml",
        "include: [lib/hosts.yaml, lib/base.yaml]\nsites: {v300: {hosts: {b: {}}}}\n",
    )
    files = cmk_up._with_includes([top], (), set())
    assert [p.name for p, _ in files] == ["base.yaml", "hosts.yaml", "top.yaml"]
    merged = cmk_up.merged_playbooks([top])
    assert "include" not in merged
    assert merged["defaults"] == {"seed": 1}
    assert set(merged["sites"]["v300"]["hosts"]) == {"a", "b"}


@pytest.mark.parametrize(
    ("files", "error"),
    [
        ({"a.yaml": "include: b.yaml\n", "b.yaml": "include: a.yaml\n"}, "include cycle"),
        ({"a.yaml": "include: [1]\n"}, "include must be a path or a list of paths"),
        ({"a.yaml": "include: b.yaml\n", "b.yaml": "include: gone.yaml\n"}, "cannot read"),
    ],
)
def test_bad_includes_are_playbook_errors(
    tmp_path: Path, files: dict[str, str], error: str
) -> None:
    """A cycle, a bad value or a missing file stops the load and names the includer."""
    for name, text in files.items():
        _playbook(tmp_path / name, text)
    with pytest.raises(cmk_up.PlaybookError, match=error) as caught:
        cmk_up.merged_playbooks([tmp_path / "a.yaml"])
    assert len(files) == 1 or "a.yaml: include: " in str(caught.value)


@pytest.mark.parametrize(
    ("spec", "version_dir", "matches"),
    [
        ("3.0>=2026.09.29", "3.0.0-2026.09.29.pro", True),
        ("3.0>=2026.09.29", "3.0.0-2026.09.30.pro", True),
        ("3.0>=2026.09.29", "3.0.0-2026.09.28.pro", False),
        ("3.0>2026.09.29", "3.0.0-2026.09.29.pro", False),
        ("3.0>2026.09.29", "3.0.0-2026.09.30.pro", True),
        ("3.0>=2026-09-29", "3.0.0-2026.09.29.pro", True),  # dashes read as dots
        ("3.0>=2026.09.29", "3.1.0-2026.09.30.pro", False),  # another branch
        ("3.0>=2026.09.29", "3.0.0p1.pro", False),  # a release has no date to compare
        ("2.4.0>=2026.01.01", "2.4.0-2026.02.01.cee", True),
    ],
)
def test_a_date_bound_matches_daily_builds_from_that_date(
    spec: str,
    version_dir: str,
    matches: bool,
) -> None:
    """`3.0>=DATE` takes an installed daily of the branch only if it is new enough."""
    assert cmk_up.VersionSpec("v", spec).matches(version_dir) is matches


def test_only_a_date_bound_checks_what_was_installed() -> None:
    """A local deb or a '-daily' spec is taken as cmk-dev-install reports it."""
    setup = object.__new__(cmk_up.Setup)
    setup.installed_versions = []
    setup._check_installed(cmk_up.VersionSpec("own", "own"), "2.4.0p1.cee", set())
    with pytest.raises(cmk_up.SiteError, match="no such daily build yet"):
        setup._check_installed(
            cmk_up.VersionSpec("v", "3.0>2026.09.30"), "3.0.0-2026.09.30.pro", set()
        )
    assert setup.installed_versions == ["3.0.0-2026.09.30.pro"]  # the revert removes it


def test_a_date_bound_installs_the_branch_newest_daily() -> None:
    """cmk-dev-install gets the branch (its newest daily), never the bound itself."""
    version = cmk_up.VersionSpec("v", "3.0>=2026.09.29")
    assert cmk_up.Setup._install_argv(version) == ["3.0", "--edition", "pro"]
    assert cmk_up._load_versions({"v": {"spec": "2.4>2026.01.01"}})["v"].bound == (
        "2.4",
        ">",
        "2026.01.01",
    )
    with pytest.raises(cmk_up.PlaybookError, match="a date bound reads"):
        cmk_up._load_versions({"v": {"spec": "3.0=>2026.09.29"}})
    with pytest.raises(cmk_up.PlaybookError, match="exclude each other"):
        cmk_up._load_versions({"v": {"spec": "3.0>=2026.09.29", "local_path": "x.deb"}})


def test_host_groups_load_in_both_forms_and_are_reverted(tmp_path: Path) -> None:
    """`name: alias` and the list form both give the alias; a created group is reverted."""
    path = _playbook(
        tmp_path / "a.yaml",
        "sites:\n"
        "  v300: {host_groups: {web: Web servers}}\n"
        "  v301: {version: '3.0', host_groups: [{name: db, alias: Databases}]}\n",
    )
    specs = cmk_up.load_playbook(path, {}).phases[0].specs
    alias = cmk_up._group_alias
    assert {
        spec.name: {name: alias(name, raw, name) for name, raw in spec.host_groups.items()}
        for spec in specs
    } == {"v300": {"web": "Web servers"}, "v301": {"db": "Databases"}}
    kind = cmk_up.HOST_GROUP.kind
    assert kind in cmk_up.Setup._UNDO_ORDER
    undo_path = cmk_up.Setup._UNDO_PATHS[kind]
    assert undo_path.format("web") == cmk_up.HOST_GROUP.path("web")


def test_relation_jobs_fall_back_to_the_name_before_the_rename() -> None:
    """A site from before 2026-10-02 answers 404 to the detection: the discovery is asked."""
    calls: list[str] = []

    def internal(_method: str, path: str, **_options: object) -> SimpleNamespace:
        calls.append(path)
        missing = path.startswith(f"/domain-types/{cmk_up.RELATION_DOMAIN}/")
        return SimpleNamespace(
            status_code=404 if missing else 200,
            json=lambda: {"job_id": "j1", "running": False, "scan": {}},
        )

    runner = SimpleNamespace(
        step=lambda _what: None,
        _internal=internal,
        _relation_domain=cmk_up.RELATION_DOMAIN,
        api=SimpleNamespace(expect=lambda *_args: None),
        spec=SimpleNamespace(verify_timeout=5),
    )
    as_runner = cast("cmk_up.SiteRunner", runner)
    runner._relation_action = lambda action, payload: cmk_up.SiteRunner._relation_action(
        as_runner, action, payload
    )
    assert cmk_up.SiteRunner._relation_job_start(as_runner, "scan", {}, "scan") == "j1"
    assert calls == [
        "/domain-types/host_relation_detection/actions/scan/invoke",
        "/domain-types/host_relation_discovery/actions/scan/invoke",
        "/objects/host_relation_discovery/j1",
    ]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("versions: {'3.0': {edition: comunity}}\nsites: {v300: {}}\n", "edition 'comunity'"),
        ("sites: {v3-00: {}}\n", "'v3-00' is no valid site name"),
        ("sites: {a_site_name_too_long: {}}\n", "is no valid site name"),
        ("sites: {v300: {remotes: [v300-r1]}}\n", "remote 'v300-r1' is no valid site name"),
        ("sites: {v300: {verify_timeout: soon}}\n", "verify_timeout must be a whole number"),
        ("versions: {'3.0': {keep_updated: 'no'}}\nsites: {v300: {}}\n", "keep_updated must"),
        ("sites: {v300: {hosts: {h: {shadow: 'no'}}}}\n", "'h': shadow must be true or false"),
        ("sites: {v300: {hosts: {h: {register_agent: 1}}}}\n", "register_agent must be true"),
    ],
)
def test_values_are_checked_at_load(tmp_path: Path, text: str, error: str) -> None:
    """A misspelt edition, an omd-invalid site name or a non-bool flag stops the load."""
    with pytest.raises(cmk_up.PlaybookError, match=error):
        cmk_up.load_playbook(_playbook(tmp_path / "a.yaml", text), {})


def test_every_edition_cmk_dev_install_knows_is_accepted(tmp_path: Path) -> None:
    """The editions come from cmk-dev-install itself, old and new names alike."""
    assert {"community", "pro", "ultimate", "ultimatemt", "cloud", "cre", "cee"} <= set(
        cmk_up.EDITIONS
    )
    path = _playbook(
        tmp_path / "a.yaml", "versions: {'3.0': {edition: community}}\nsites: {v300: {}}\n"
    )
    assert cmk_up.load_playbook(path, {}).versions["3.0"].edition == "community"


def test_a_site_checkout_is_resolved_against_the_playbook(tmp_path: Path) -> None:
    """`checkout:` per site or under defaults, relative to the playbook; it must exist."""
    (tmp_path / "co").mkdir()
    path = _playbook(
        tmp_path / "a.yaml",
        "defaults: {checkout: co}\nsites: {v300: {}, v301: {checkout: /}, v302: {}}\n",
    )
    specs = cmk_up.load_playbook(path, {}).phases[0].specs
    assert [spec.checkout for spec in specs] == [tmp_path / "co", Path("/"), tmp_path / "co"]
    missing = _playbook(tmp_path / "b.yaml", "sites: {v300: {checkout: nowhere}}\n")
    with pytest.raises(cmk_up.PlaybookError, match=r"'v300': checkout .*nowhere is no directory"):
        cmk_up.load_playbook(missing, {})


def test_deploy_checkout_looks_where_it_is_told(tmp_path: Path) -> None:
    """Outside a git checkout the reason names the directory it looked at."""
    root, why = cmk_up.deploy_checkout("3.0.0p1.pro", tmp_path)
    assert root is None
    assert str(tmp_path.name) in why and "checkout:" in why


def test_deploy_checkout_without_venv_says_make_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout without its venv is refused with the command that makes one."""
    monkeypatch.setattr(cmk_up, "git_toplevel", lambda _here: tmp_path)
    (tmp_path / "defines.make").write_text("BRANCH_VERSION     := 3.0.0\n")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/cmk-dev-deploy.py").write_text("")
    root, why = cmk_up.deploy_checkout("3.0.0p1.pro", tmp_path)
    assert root is None
    assert ".venv/bin/python3" in why and "make .venv" in why


def test_enrolled_profile_keeps_what_differs_from_a_fresh_site() -> None:
    """Stock values and keys or values the schema refuses are left out; the rest loads."""
    ext = {
        "interface_options": {
            "interface_theme": "dark",
            "sidebar_position": "right",
            "show_mode": "nonsense",
            "time_picker": {"start_of_week": "monday"},
        },
        "temperature_unit": "default",
        "language": "de",
        "start_url": "welcome_page",
    }
    profile = cmk_up._enrolled_profile(ext)
    assert profile == {"interface_options": {"interface_theme": "dark"}, "language": "de"}
    assert cmk_up._profile(profile, "user") == profile


def test_user_profile_settings_are_checked_and_sent(tmp_path: Path) -> None:
    """interface_options and friends go into the REST body as given; unknown values stop the load."""
    path = _playbook(
        tmp_path / "a.yaml",
        "sites: {v300: {users: {red: {interface_options: {mega_menu_icons: entry},"
        " temperature_unit: celsius}}}}\n",
    )
    (spec,) = cmk_up.load_playbook(path, {}).phases[0].specs
    assert cmk_up._profile(spec.users["red"], "red") == {
        "interface_options": {"mega_menu_icons": "entry"},
        "temperature_unit": "celsius",
    }
    for bad, error in (
        ("{interface_options: {mega_menu_icons: all}}", "mega_menu_icons must be one of topic"),
        ("{interface_options: {icons: entry}}", "unknown"),
        ("{temperature_unit: kelvin}", "temperature_unit must be one of"),
        ("{disable_login: 'no'}", "disable_login must be true or false"),
        ("{colour: red}", "unknown"),
    ):
        text = f"sites: {{v300: {{users: {{red: {bad}}}}}}}\n"
        with pytest.raises(cmk_up.PlaybookError, match=error):
            cmk_up.load_playbook(_playbook(tmp_path / "b.yaml", text), {})


def test_user_profile_merges_defaults_and_site(tmp_path: Path) -> None:
    """`defaults: user_profile` under the site's own, deep-merged and checked."""
    path = _playbook(
        tmp_path / "a.yaml",
        "defaults: {user_profile: {interface_options: {mega_menu_icons: entry}, language: de}}\n"
        "sites:\n"
        "  v300: {user_profile: {interface_options: {show_mode: enforce_show_more}}}\n"
        "  v301: {}\n",
    )
    specs = cmk_up.load_playbook(path, {}).phases[0].specs
    assert [spec.user_profile for spec in specs] == [
        {
            "interface_options": {"show_mode": "enforce_show_more", "mega_menu_icons": "entry"},
            "language": "de",
        },
        {
            "interface_options": {"show_mode": "default_show_more", "mega_menu_icons": "entry"},
            "language": "de",
        },
    ]
    bad = _playbook(tmp_path / "b.yaml", "sites: {v300: {user_profile: {fullname: X}}}\n")
    with pytest.raises(cmk_up.PlaybookError, match="user_profile: unknown key"):
        cmk_up.load_playbook(bad, {})


def test_user_profiles_reach_every_human_user_once() -> None:
    """Automation users are left out, a correct profile is kept, a user's own setting wins;
    --verify compares the same users."""
    users = {
        "cmkadmin": {"interface_options": {"mega_menu_icons": "entry"}},
        "red": {"interface_options": {"mega_menu_icons": "topic"}},
        "automation": {"auth_option": {"auth_type": "automation"}},
    }
    sent: list[tuple[str, object]] = []
    rows: list[tuple[str, str]] = []

    def request(method: str, path: str, **options: object) -> SimpleNamespace:
        value = [{"id": name, "extensions": ext} for name, ext in users.items()]
        if method == "PUT":
            sent.append((path, options.get("payload")))
        # astrein: disable=http-status-literal
        return SimpleNamespace(status_code=200, json=lambda: {"value": value})

    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cmk_up.SiteSpec(
        name="v300",
        url="",
        user="cmkadmin",
        secret=cmk_up.DEFAULTS["secret"],
        on_conflict="skip",
        folder="/",
        transport="inline",
        verify_timeout=1,
        users={"red": {"interface_options": {"show_mode": "default_show_more"}}},
        user_profile={"interface_options": {"mega_menu_icons": "entry"}},
    )
    runner.api = SimpleNamespace(request=request, expect=lambda r, *_a: r, dry_run=False)  # type: ignore[assignment]
    setattr(runner, "record", lambda _kind, name, action, *_a: rows.append((name, action)))
    runner.apply_user_profiles()
    assert rows == [("cmkadmin", "kept"), ("red", "updated")]
    rows.clear()  # the fake site still answers the old profiles: red's is off
    failures = runner.verify_user_profiles()
    assert len(failures) == 1
    assert "red" in failures[0]
    assert rows[-1] == ("user profiles 1 of 2", "failed")
    assert sent == [
        (
            "/objects/user_config/red",
            {"interface_options": {"mega_menu_icons": "entry", "show_mode": "default_show_more"}},
        )
    ]


def test_users_see_more_unless_the_playbook_says_otherwise(tmp_path: Path) -> None:
    """The built-in profile unfolds hidden menu entries; a playbook can set it back."""
    path = _playbook(
        tmp_path / "a.yaml",
        "sites: {v300: {}, v301: {user_profile: {interface_options: {show_mode: default}}}}\n",
    )
    specs = cmk_up.load_playbook(path, {}).phases[0].specs
    assert [spec.user_profile["interface_options"]["show_mode"] for spec in specs] == [
        "default_show_more",
        "default",
    ]


def test_a_version_no_site_runs_on_is_left_out_unless_forced(tmp_path: Path) -> None:
    """Only versions a site needs reach the plan; force_install keeps one anyway."""
    path = _playbook(
        tmp_path / "a.yaml",
        "versions: {'2.4': {}, '2.3': {force_install: true}, own: {spec: '3.0'}}\n"
        "sites: {v240: {}}\n",
    )
    playbook = cmk_up.load_playbook(path, {})
    plan = cmk_up.SetupPlan.build(
        playbook.versions, playbook.phases[0].specs, cmk_up.Inventory(versions=[], sites={})
    )
    assert plan.unused == ["own"]
    assert sorted(plan.resolved) == ["2.3", "2.4"]
    assert [version.name for version in plan.to_install()] == ["2.4", "2.3"]


def test_keep_updated_moves_an_existing_site_to_the_newest_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing site on a keep_updated version is omd-updated onto the new build (stopped
    around it when running); one already there is kept, a protected one is left alone."""
    path = _playbook(
        tmp_path / "a.yaml",
        "versions: {nightly: {spec: '3.0', keep_updated: true}}\n"
        "sites: {v300: {version: nightly}, v301: {version: nightly}}\n",
    )
    playbook = cmk_up.load_playbook(path, {})
    inventory = cmk_up.Inventory(
        versions=["3.0.0-2026.10.19.pro"], sites={"v300": "3.0.0-2026.10.19.pro"}
    )
    plan = cmk_up.SetupPlan.build(playbook.versions, playbook.phases[0].specs, inventory)
    assert [step.name for step in plan.to_update()] == ["v300"]  # v301 is to be created
    plan.resolved["nightly"] = "3.0.0-2026.10.21.pro"  # what install_versions found

    setup = object.__new__(cmk_up.Setup)
    setup.plan, setup.inventory = plan, inventory
    setup.opts = argparse.Namespace(dry_run=False)
    calls: list[tuple[str, ...]] = []
    rows: list[tuple[str, str]] = []

    def sudo(*cmd: str, what: str) -> str:
        assert what
        calls.append(cmd)
        return ""

    monkeypatch.setattr(setup, "sudo", sudo)
    monkeypatch.setattr(setup, "_answers", lambda _spec: True)
    monkeypatch.setattr(setup, "_wait_ready", lambda _spec: None)
    monkeypatch.setattr(
        setup, "record", lambda _s, _k, ident, action, _n="": rows.append((ident, action))
    )

    setup.update_sites()
    assert calls == [
        ("omd", "stop", "v300"),
        ("omd", "-f", "-V", "3.0.0-2026.10.21.pro", "update", "--conflict=install", "v300"),
        ("omd", "start", "v300"),
    ]
    assert inventory.sites["v300"] == "3.0.0-2026.10.21.pro"
    setup.update_sites()  # already there
    monkeypatch.setattr(cmk_up.SETTINGS, "protected", frozenset({"v300"}))
    plan.resolved["nightly"] = "3.0.0-2026.10.22.pro"
    setup.update_sites()
    assert rows == [("v300", "updated"), ("v300", "kept"), ("v300", "skipped")]
    assert len(calls) == 3


def test_an_unreachable_download_server_offers_the_installed_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only when the server is out of reach, a matching build is installed and the human
    says yes; a local .deb or a reachable server is no reason to fall back."""
    path = _playbook(
        tmp_path / "a.yaml",
        "versions: {nightly: {spec: '3.0', keep_updated: true}}\nsites: {v300: {version: nightly}}\n",
    )
    playbook = cmk_up.load_playbook(path, {})
    version = playbook.versions["nightly"]
    setup = object.__new__(cmk_up.Setup)
    setup.inventory = cmk_up.Inventory(
        versions=["2.4.0p1.cee", "3.0.0-2026.10.21.pro", "3.0.0-2026.10.22.pro"], sites={}
    )
    asked: list[str] = []
    answer = [True]

    def ask(title: str, question: str) -> bool:
        asked.append(f"{title}: {question}")
        return answer[0]

    setup.log = SimpleNamespace(ask=ask)  # type: ignore[assignment]
    monkeypatch.setattr(cmk_up, "reachable", lambda _host: False)
    assert setup._offline_fallback(version) == "3.0.0-2026.10.22.pro"
    assert "download.checkmk.com" in asked[0]
    answer[0] = False
    assert setup._offline_fallback(version) is None
    monkeypatch.setattr(cmk_up, "reachable", lambda _host: True)
    assert setup._offline_fallback(version) is None
    assert len(asked) == 2  # a reachable server: nothing to ask


def test_the_ask_dialog_answers_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """y and Enter on yes say yes, n and Esc say no; plain mode without a terminal says no."""

    async def scenario() -> list[bool]:
        app = _app(monkeypatch)
        answers = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            for key in ("y", "n", "escape", "enter"):
                app.ask_question("download.checkmk.com unreachable", "use the installed one?")
                await pilot.pause()
                assert isinstance(app.screen, cmk_up.AskScreen)
                await pilot.press(key)
                await pilot.pause()
                answers.append(app.ui._answer.get_nowait())
        return answers

    assert asyncio.run(scenario()) == [True, False, False, True]
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert cmk_up.PlainUI().ask("title", "question?") is False


def test_redeploy_forgets_the_deploy_state_through_the_tool(tmp_path: Path) -> None:
    """The forget step calls cmk-dev-deploy's own delete_state for /omd/sites/<site>."""
    state = tmp_path / "packages/cmk-dev-deploy/cmk/dev_deploy/state"
    state.mkdir(parents=True)
    (state / "deploy_state.py").write_text(
        "from pathlib import Path\n"
        "def state_file_path(site): return Path('/var/tmp/cmk-dev-deploy') / site.name\n"
        "def delete_state(site): Path('deleted').write_text(str(site))\n"
    )
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python3").symlink_to(sys.executable)
    out = subprocess.run(
        cmk_up.forget_argv(tmp_path, "v300"),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out == "forgetting /var/tmp/cmk-dev-deploy/v300\n"
    assert (tmp_path / "deleted").read_text() == "/omd/sites/v300"


def test_deploy_runs_once_before_it_watches() -> None:
    """--full only on the first run; the watcher, which never deploys at its start, follows."""
    co = Path("/co")
    head = [str(co / ".venv/bin/python3"), str(co / "scripts/cmk-dev-deploy.py")]
    assert cmk_up.deploy_argvs(co, "v300", full=True, watch=True) == [
        [*head, "--full", "--site", "v300", "-v"],
        [*head, "--watch", "--site", "v300", "-v"],
    ]
    assert cmk_up.deploy_argvs(co, "v300", full=False, watch=False) == [
        [*head, "--site", "v300", "-v"]
    ]


def _watch(tmp_path: Path, steps: list[list[str]], *, stop_after: float = 0) -> list[str]:
    lines: list[str] = []
    watcher = cmk_up.Watcher(tmp_path, "v300", lambda _src, line: lines.append(line), steps)
    if stop_after:
        time.sleep(stop_after)
        watcher.stop()
    watcher._thread.join(timeout=20)
    return [line for line in lines if not line.startswith("$ ")]


def test_the_watcher_runs_its_steps_in_order_and_stops_on_failure(tmp_path: Path) -> None:
    """Exit 2 (deployed, a service failed) goes on, anything else ends the sequence."""
    ended = cmk_up.WATCHER_ENDED
    assert _watch(tmp_path, [["sh", "-c", "echo a; exit 2"], ["echo", "b"]]) == [
        "a",
        "b",
        f"{ended} (rc=0)",
    ]
    assert _watch(tmp_path, [["sh", "-c", "exit 1"], ["echo", "b"]]) == [f"{ended} (rc=1)"]


def test_a_stale_end_line_leaves_the_next_watcher_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Redeploy: the stopped watcher's last line arrives after its successor started."""

    async def scenario() -> tuple[object, object]:
        app = _app(monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            successor = SimpleNamespace(ended=False, failed=False, stopped=False)
            window = cmk_up._SiteWindow("v300", "3.0.0p1.pro", [], None, watcher=successor)  # type: ignore[arg-type]
            app._cu_sites["v300"] = window
            app._cu_tail_line("v300", "deploy", f"{cmk_up.WATCHER_ENDED} (rc=0)")
            kept = window.watcher
            successor.ended = True
            app._cu_tail_line("v300", "deploy", f"{cmk_up.WATCHER_ENDED} (rc=0)")
            return kept, window.watcher

    kept, after = asyncio.run(scenario())
    assert kept is not None
    assert after is None


def test_a_watcher_that_cannot_start_still_ends(tmp_path: Path) -> None:
    """A missing launcher is a line in the pane and the end line, not a dead thread."""
    lines = _watch(tmp_path, [[str(tmp_path / "no-such-launcher")], ["echo", "late"]])
    assert lines[0].startswith("cannot start: ")
    assert lines[1:] == [f"{cmk_up.WATCHER_ENDED} (rc=-1)"]


def test_a_stopped_watcher_starts_no_further_step(tmp_path: Path) -> None:
    """stop() during the first step: SIGINT ends it, the second never runs."""
    lines = _watch(tmp_path, [["sleep", "30"], ["echo", "late"]], stop_after=0.5)
    assert "late" not in lines
    assert lines[-1].startswith(cmk_up.WATCHER_ENDED)


def _cloud_plan(tmp_path: Path, extra: str = "") -> cmk_up.SetupPlan:
    """v300 to be created on a cloud build, the existing ex1 on pro, the existing ex2 on cloud"""
    path = _playbook(
        tmp_path / "a.yaml",
        f"{extra}versions: {{cloud: {{spec: '3.0', edition: cloud}}}}\n"
        "sites: {v300: {version: cloud}, ex1: {}, ex2: {}}\n",
    )
    playbook = cmk_up.load_playbook(path, {})
    inventory = cmk_up.Inventory(
        versions=["3.0.0-2026.10.19.pro", "3.0.0-2026.10.19.cloud"],
        sites={"ex1": "3.0.0-2026.10.19.pro", "ex2": "3.0.0-2026.10.19.cloud"},
    )
    return cmk_up.SetupPlan.build(playbook.versions, playbook.phases[0].specs, inventory)


def test_mock_auth_runs_for_the_cloud_sites_the_mode_names(tmp_path: Path) -> None:
    """Created and existing cloud sites count as the mode says."""
    plan = _cloud_plan(tmp_path)
    assert [plan.edition(step) for step in plan.sites] == ["cloud", "pro", "cloud"]
    assert [plan.needs_mock_auth(mode) for mode in cmk_up.MOCK_AUTH_MODES] == [
        True,
        True,
        True,
        False,
    ]
    plan.sites = [step for step in plan.sites if step.name != "v300"]  # nothing created
    assert [plan.needs_mock_auth(mode) for mode in cmk_up.MOCK_AUTH_MODES] == [
        True,
        False,
        True,
        False,
    ]


def test_mock_auth_layers_command_line_playbook_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command line beats the playbook beats the config file."""
    path = _playbook(tmp_path / "a.yaml", "mock_auth: always\nsites: {v300: {}}\n")
    config = tmp_path / "cmk-up.toml"
    config.write_text('mock_auth = "never"\n')
    monkeypatch.setattr(cmk_up, "_plan", lambda _prepared, _log: None)
    log = cmk_up.Log(verbose=False)

    def effective(*argv: str, playbook: Path = path) -> str | None:
        opts = cmk_up.parse_args([str(playbook), "--config", str(config), "--no-alert", *argv])
        opts.playbook = playbook
        cmk_up.prepare(opts, log)
        return cast("str | None", opts.mock_auth)

    assert effective("--mock-auth", "created-cloud-sites") == "created-cloud-sites"
    assert effective() == "always"
    assert effective(playbook=_playbook(tmp_path / "b.yaml", "sites: {v300: {}}\n")) == "never"
    with pytest.raises(cmk_up.PlaybookError, match="mock_auth must be one of"):
        cmk_up.load_playbook(_playbook(tmp_path / "c.yaml", "mock_auth: yes\nsites: {}\n"), {})


def test_mock_auth_starts_once_and_goes_with_the_revert_unless_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One server, ours only if we started it, stopped by the revert, kept by --keep."""
    setup = object.__new__(cmk_up.Setup)
    setup.plan, setup.mock_auth = _cloud_plan(tmp_path), None
    setup.opts = argparse.Namespace(dry_run=False, keep=False, mock_auth=None)
    rows: list[tuple[str, str]] = []
    monkeypatch.setattr(
        setup, "record", lambda _s, kind, _i, action, _n="": rows.append((kind, action))
    )
    monkeypatch.setattr(setup, "prime_sudo", lambda: None)
    setup.log, setup.installed_agent = cmk_up.Log(verbose=False), False
    for journal in ("created_objects", "rule_ids", "created_sites", "installed_versions"):
        setattr(setup, journal, [])
    for journal in ("created_files", "created_connections", "started_sites"):
        setattr(setup, journal, [])
    setup.settings = {}
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    started: list[SimpleNamespace] = []

    def fake_mock_auth() -> SimpleNamespace:
        started.append(SimpleNamespace(stopped=False, proc=SimpleNamespace(pid=42)))
        started[-1].stop = lambda: setattr(started[-1], "stopped", True)
        return started[-1]

    monkeypatch.setattr(cmk_up, "MockAuth", fake_mock_auth)
    monkeypatch.setattr(cmk_up, "is_port_in_use", lambda _port: True)
    setup.start_mock_auth()  # something already listens: not ours to start or stop
    assert (started, setup.mock_auth, rows) == ([], None, [("mock auth", "kept")])

    monkeypatch.setattr(cmk_up, "is_port_in_use", lambda _port: False)
    setup.start_mock_auth()
    assert len(started) == 1 and setup._journaled()
    setup.opts.keep = True
    setup.__exit__(None, None, None)
    assert not started[0].stopped
    setup.opts.keep = False
    setup._undo_mock_auth()
    assert started[0].stopped and setup.mock_auth is None
    assert rows[1:] == [("mock auth", "started"), ("mock auth", "stopped")]

    setup.opts.mock_auth = "never"
    setup.start_mock_auth()
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", False)
    setup.opts.mock_auth = "always"
    setup.start_mock_auth()
    assert len(started) == 1 and rows[-1] == ("mock auth", "skipped")


def test_purge_takes_every_phase_folder_of_a_site_once(tmp_path: Path) -> None:
    """A later phase must not wipe what an earlier one built: one purge per site, first."""
    path = _playbook(
        tmp_path / "a.yaml",
        "phases:\n"
        "  - {name: one, sites: {v300: {hosts: {a: {folder: /x}}}}}\n"
        "  - {name: two, sites: {v300: {hosts: {b: {folder: /y}}}, v240: {hosts: {c: {}}}}}\n",
    )
    phases = cmk_up.load_playbook(path, {}).phases
    assert cmk_up.purge_folders(phases) == {"v300": {"/x", "/y"}, "v240": {"/cmk-up"}}
    setup = SimpleNamespace(unpurged=cmk_up.purge_folders(phases))
    runs = [
        setup.unpurged.pop(spec.name, set()) for phase in phases for spec in phase.specs
    ]  # what SiteRunner.run does per phase and site
    assert runs == [{"/x", "/y"}, set(), {"/cmk-up"}]


def test_demo_gui_falls_back_to_rest_and_stops_after_a_few(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mode decides the kinds, DEMO_GUI_MAX the count; a GUI failure is a row note."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", "hybrid")
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_browser", True)
    demo = cmk_up.Demo(cmk_up.Log(verbose=False))
    done: list[str] = []
    monkeypatch.setattr(demo, "tab", lambda _spec, _edition: object())

    def recipe(_tab: object, ident: str, _body: object) -> None:
        if ident == "broken":
            raise RuntimeError("no Save button\nand a long trace")
        done.append(ident)

    monkeypatch.setitem(cmk_up.GUI_RECIPES, "host", recipe)
    spec = cast("cmk_up.SiteSpec", SimpleNamespace(name="v300"))
    notes = [demo.gui(spec, "pro", "host", ident, {}) for ident in ("a", "broken", "c", "d")]
    assert notes == [
        cmk_up.GUI_DONE,
        "GUI failed: no Save button, done via REST",
        cmk_up.GUI_DONE,
        None,  # DEMO_GUI_MAX had theirs: plain REST
    ]
    assert done == ["a", "c"]
    assert demo.gui(spec, "pro", "rule", "r", {}) is None  # rules only with --demo=full
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_browser", False)  # a dry run
    assert not demo.wants("v240", "user")


def test_demo_gui_creates_rest_completes_and_checks() -> None:
    """The GUI types the names; REST checks it is there and adds the rest of the body."""
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cast("cmk_up.SiteSpec", SimpleNamespace(name="v300", on_conflict="skip"))
    runner.phase = cast("cmk_up.Phase", SimpleNamespace(name="main"))
    runner.setup, runner.edition = None, "pro"
    runner.log, runner.rows = cmk_up.Log(verbose=False), []
    runner.demo = cast(
        "cmk_up.Demo",
        SimpleNamespace(
            gui=lambda *_a: cmk_up.GUI_DONE, show=lambda *_a: pytest.fail("shown though made")
        ),
    )
    answers = iter([404, 200, 200])  # the probe, the check after the GUI, the PUT
    calls: list[str] = []

    def request(method: str, path: str, **_options: object) -> SimpleNamespace:
        calls.append(f"{method} {path}")
        return SimpleNamespace(status_code=next(answers))

    runner.api = cast("cmk_up.Api", SimpleNamespace(request=request, expect=lambda r, *_a: r))
    action = runner.ensure(cmk_up.USER, "red", {"username": "red"}, {"fullname": "Red"})
    assert action == "created" and runner.rows[-1].note == cmk_up.GUI_DONE
    assert calls == ["GET /objects/user_config/red"] * 2 + ["PUT /objects/user_config/red"]


def _opts(path: Path, *more: str) -> argparse.Namespace:
    opts = cmk_up.parse_args([str(path), *more])
    opts.playbook = path
    return opts


def test_demo_without_playwright_says_how_to_get_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before any screen comes up, with the install hint - a playbook's `demo:` too."""
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    path = _playbook(tmp_path / "a.yaml", "demo: showcase\nsites: {v300: {}}\n")
    with pytest.raises(cmk_up.PlaybookError, match="checkout has it in its `.venv`"):
        cmk_up.prepare(_opts(path), cmk_up.Log(verbose=False))


@pytest.mark.parametrize(
    ("playbook", "cli", "expected"),
    [
        ("demo: full\n", [], "full"),
        ("demo: full\n", ["--demo=off"], None),
        ("demo: off\n", ["--demo"], "hybrid"),
        ("", [], None),
    ],
)
def test_demo_comes_from_the_playbook_unless_the_command_line_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    playbook: str,
    cli: list[str],
    expected: str | None,
) -> None:
    """`demo:` in the playbook, --demo above it, 'off' on either side switches it off."""
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    monkeypatch.setattr(cmk_up, "_plan", lambda *_a: None)
    path = _playbook(tmp_path / "a.yaml", playbook + "sites: {v300: {}}\n")
    cmk_up.prepare(_opts(path, "--dry-run", *cli), cmk_up.Log(verbose=False))
    assert cmk_up.SETTINGS.demo == expected


@pytest.mark.parametrize(
    ("playbook", "cli", "expected"),
    [
        ("", [], True),
        ("complain: false\n", [], False),
        ("complain: false\n", ["--complain"], True),
        ("complain: true\n", ["--no-complain"], False),
    ],
)
def test_complain_is_on_unless_the_playbook_or_command_line_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    playbook: str,
    cli: list[str],
    *,
    expected: bool,
) -> None:
    """On by default; `complain:` in the playbook, the command line above it."""
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    monkeypatch.setattr(cmk_up, "_plan", lambda *_a: None)
    path = _playbook(tmp_path / "a.yaml", playbook + "sites: {v300: {}}\n")
    cmk_up.prepare(_opts(path, "--dry-run", *cli), cmk_up.Log(verbose=False))
    assert cmk_up.SETTINGS.complain is expected


def test_complain_in_a_playbook_is_true_or_false(tmp_path: Path) -> None:
    """YAML's true or false only, like every yes/no key."""
    path = _playbook(tmp_path / "a.yaml", "complain: loud\nsites: {v300: {}}\n")
    with pytest.raises(cmk_up.PlaybookError, match="complain must be true or false"):
        cmk_up.load_playbook(path, {})


def test_a_wrong_demo_in_the_playbook_is_refused(tmp_path: Path) -> None:
    """The same check as mock_auth's."""
    path = _playbook(tmp_path / "a.yaml", "demo: loud\nsites: {v300: {}}\n")
    with pytest.raises(cmk_up.PlaybookError, match="demo must be one of hybrid, showcase"):
        cmk_up.load_playbook(path, {})


def test_demo_tab_types_what_the_run_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only with --demo; a queued line is typed, then lands in the Demo log."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert", "--demo"])
    opts.playbook = Path(opts.playbook)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", opts.demo)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_speed", 20.0)

    async def scenario() -> list[str]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(120, 40)) as pilot:
            app.ui.pending.append(("demo", ("$ omd start v300", "cmd")))
            for _ in range(10):
                await pilot.pause(0.05)
            view = app.query_one("#demoview", LockingRichLog)
            return [strip.text for strip in view.lines]

    assert asyncio.run(scenario()) == ["$ omd start v300"]
    assert cmk_up.parse_args(["x.yaml", "--demo=full"]).demo == "full"


def test_complaints_once_into_log_and_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only with --complain; each once per run, italic in the log, coloured by kind (not
    italic) in the findings tab above a legend of the kinds."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert", "--complain"])
    opts.playbook = Path(opts.playbook)
    monkeypatch.setattr(cmk_up.SETTINGS, "complain", True)

    async def scenario() -> tuple[list[str], list[str], str, str]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(120, 40)) as pilot:
            for _ in range(2):
                app.run_log.complain("reschedule")
            await pilot.pause(0.3)
            app.query_one("#tabs", TabbedContent).active = "complaints"  # a hidden log waits
            await pilot.pause(0.1)
            lines = app.query_one("#complainview", RichLog).lines
            tab = [s.text for s in lines]
            style = str(next(seg.style for seg in lines[0] if seg.text.strip()))
            log = [s.text for s in app.query_one("#logview", LockingRichLog).lines]
            legend = str(app.query_one("#complain-legend", Static).render())
            return tab, log, style, legend

    tab, log, style, legend = asyncio.run(scenario())
    assert "red" in style and "italic" not in style  # reschedule needs root: security
    assert legend == "■ security  ■ robustness  ■ performance  ■ API  ■ UI  ■ dev-only"
    assert sum("• No REST endpoint" in line for line in tab) == 1
    assert sum("✎ No REST endpoint" in line for line in log) == 1
    monkeypatch.setattr(cmk_up.SETTINGS, "complain", False)
    quiet = cmk_up.Log(ui=cmk_up.PlainUI(color=False))
    quiet.complain("reschedule")
    assert not quiet.complained


def test_finished_dialog_is_the_green_problem_dialog() -> None:
    """The end of a playbook says so in green; Escape closes it like a problem."""

    async def scenario() -> tuple[bool, str, int]:
        app: App[None] = App()
        async with app.run_test() as pilot:
            app.push_screen(
                cmk_up.ProblemScreen("playbook 'x' finished", ["v300: 1 created"], "", ok=True)
            )
            await pilot.pause()
            dialog = app.screen.query_one("#problem-dialog")
            title = str(app.screen.query_one("#problem-title", Label).render())
            green = dialog.has_class("-ok")
            await pilot.press("escape")
            await pilot.pause()
            return green, title, len(app.screen_stack)

    assert asyncio.run(scenario()) == (True, "✓ playbook 'x' finished", 1)


def test_demo_pause_holds_the_run_until_continued(monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo tab's button pauses; the next visible step waits until it is pressed again."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert", "--demo"])
    opts.playbook = Path(opts.playbook)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", opts.demo)

    async def scenario() -> tuple[str, bool, str, bool]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.click("#demo-pause")
            await pilot.pause()
            paused_label = str(app.query_one("#demo-pause", Button).label)
            held = threading.Thread(target=app.run_log.browser.hold)
            held.start()
            await pilot.pause(0.5)
            waiting = held.is_alive()
            await pilot.click("#demo-pause")
            await pilot.pause()
            held.join(timeout=2)
            label = str(app.query_one("#demo-pause", Button).label)
            return paused_label, waiting, label, held.is_alive()

    assert asyncio.run(scenario()) == ("▶ continue", True, "⏸ pause", False)


def test_demo_pause_goes_when_the_demo_is_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the final pause there is nothing left to pause: no button, and no pause held."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert", "--demo"])
    opts.playbook = Path(opts.playbook)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", opts.demo)

    async def scenario() -> tuple[bool, bool, bool]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.click("#demo-pause")
            await pilot.pause()
            shown = app.query_one("#demo-pause", Button).display
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            return (
                shown,
                app.query_one("#demo-pause", Button).display,
                app.run_log.browser.paused.is_set(),
            )

    assert asyncio.run(scenario()) == (True, False, False)


def test_demo_keeps_a_tab_per_site(monkeypatch: pytest.MonkeyPatch) -> None:
    """As without --demo: each site gets its own tab, in front once the site is ready."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert", "--demo"])
    opts.playbook = Path(opts.playbook)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", opts.demo)

    async def scenario() -> tuple[list[str | None], str]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            for site in ("v300", "v240"):
                app._cu_site_up(site, "3.0.0p1.pro", f"http://localhost/{site}/", None, [])
            await pilot.pause()
            app._cu_site_ready("v240")
            await pilot.pause()
            tabs = app.query_one("#tabs", TabbedContent)
            return [pane.id for pane in tabs.query(TabPane)], tabs.active

    assert asyncio.run(scenario()) == (
        ["log", "demo", "complaints", "site-v300", "site-v240"],
        "site-v240",
    )


def test_a_discovery_the_gui_started_is_waited_for_demo_wait_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job that never says finished holds the run --demo-wait, not the verify timeout."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_wait", 0.3)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cast("cmk_up.SiteSpec", SimpleNamespace(name="v300"))
    runner.phase = cast("cmk_up.Phase", SimpleNamespace(name="main"))
    runner.setup, runner.edition = None, "pro"
    runner.log, runner.rows = cmk_up.Log(verbose=False), []
    runner.demo = cast(
        "cmk_up.Demo", SimpleNamespace(gui=lambda *_a: cmk_up.GUI_DONE, show=lambda *_a: None)
    )
    # astrein: disable=http-status-literal
    running = SimpleNamespace(status_code=200, json=lambda: {"extensions": {"state": "running"}})
    runner.api = cast(
        "cmk_up.Api",
        SimpleNamespace(request=lambda *_a, **_k: running, dry_run=False),
    )
    host = cast("cmk_up.Host", SimpleNamespace(name="h1", folder="/"))
    started = time.monotonic()
    runner.discover(host, timeout=60)
    assert time.monotonic() - started < 5
    assert runner.rows[-1].note == cmk_up.GUI_DONE


def _gui_runner(request: Callable[..., object]) -> cmk_up.SiteRunner:
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cast("cmk_up.SiteSpec", SimpleNamespace(name="v300", remotes=[]))
    runner.phase = cast("cmk_up.Phase", SimpleNamespace(name="main"))
    runner.setup, runner.edition = None, "pro"
    runner.opts = cast("argparse.Namespace", SimpleNamespace(foreign_changes=False))
    runner.log, runner.rows = cmk_up.Log(verbose=False), []
    runner.demo = cast(
        "cmk_up.Demo", SimpleNamespace(gui=lambda *_a: cmk_up.GUI_DONE, show=lambda *_a: None)
    )
    runner.api = cast(
        "cmk_up.Api", SimpleNamespace(request=request, dry_run=False, expect=lambda *_a: None)
    )
    return runner


def test_rest_activates_only_after_the_guis_activation_is_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A GUI activation outlasting --demo-wait is waited out: a POST meanwhile is refused."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_wait", 0.0)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    calls: list[str] = []
    polls = iter([True, True, False])

    def request(method: str, path: str, **_kw: object) -> object:
        calls.append(method)
        running = path.endswith("/running") and next(polls)
        value = [{"id": "a", "extensions": {"is_running": True}}] if running else []
        return SimpleNamespace(
            status_code=422 if method == "POST" else 200, json=lambda: {"value": value}, headers={}
        )

    runner = _gui_runner(request)
    monkeypatch.setattr(runner, "_pending", lambda: True)
    assert runner.activate(timeout=60)
    assert calls[-1] == "POST"
    assert calls.count("GET") == 3


def test_services_the_gui_left_undecided_are_discovered_via_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An "Accept all" clicked too early leaves undecided services: REST discovers them."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_wait", 0.3)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    calls: list[tuple[str, str]] = []

    def request(method: str, path: str, **_kw: object) -> object:
        calls.append((method, path))
        table = {"local-x": {"value": "undecided"}}
        answer = {"extensions": {"state": "finished", "check_table": table}}
        # astrein: disable=http-status-literal
        return SimpleNamespace(status_code=200, json=lambda: answer)

    runner = _gui_runner(request)
    runner.discover(cast("cmk_up.Host", SimpleNamespace(name="h1", folder="/")), timeout=60)
    assert ("POST", "/domain-types/service_discovery_run/actions/start/invoke") in calls
    assert runner.rows[-1].note == "the GUI left services undecided, done via REST"


@pytest.mark.parametrize(
    ("gui_made_it", "calls", "note"),
    [
        (True, ["GET", "PUT"], cmk_up.GUI_DONE),
        (False, ["GET", "POST"], "the GUI made nothing, done via REST"),
    ],
)
def test_a_bi_object_the_gui_starts_rest_completes(
    gui_made_it: bool,
    calls: list[str],
    note: str,
) -> None:
    """The GUI types the skeleton; REST puts the whole body on it, or makes it after all."""
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cast("cmk_up.SiteSpec", SimpleNamespace(name="v300"))
    runner.edition = "pro"
    runner.demo = cast("cmk_up.Demo", SimpleNamespace(gui=lambda *_a: cmk_up.GUI_DONE))
    seen: list[str] = []

    def request(method: str, path: str, **_options: object) -> SimpleNamespace:
        seen.append(method)
        assert path == "/objects/bi_rule/r1"
        return SimpleNamespace(status_code=200 if gui_made_it or method != "GET" else 404)

    runner.api = cast("cmk_up.Api", SimpleNamespace(request=request, expect=lambda r, *_a: r))
    assert runner._create_bi("bi_rule", "r1", {"pack_id": "p"}) == note
    assert seen == calls


def test_bi_in_the_gui_packs_in_hybrid_the_rest_in_full() -> None:
    """Packs are a small form; rules and aggregations are skeletons, so only in 'full'."""
    kinds = cmk_up.DEMO_GUI_KINDS
    assert "bi_pack" in kinds["hybrid"] and not {"bi_rule", "bi_aggregation"} & kinds["hybrid"]
    assert {"bi_pack", "bi_rule", "bi_aggregation"} <= kinds["full"]
    fields = cmk_up.gui_fields("sup_aggr") | {"pack": "sup30224"}
    assert cmk_up.GUI_PAGES["bi_aggregation"].format(**fields) == (
        "wato.py?mode=bi_aggregations&pack=sup30224"
    )


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.yaml")), ids=lambda path: path.name)
def test_every_example_loads(path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shipped example that does not load is a broken demo. Dumps named after zeug_cmk's
    files are stand-ins: CI has no zeug_cmk."""

    def dump(pattern: str, *_a: object) -> Path:
        (found := tmp_path / pattern).write_text("<<<uptime>>>\n42 7\n")
        return found

    monkeypatch.setattr(cmk_up, "_discover", dump)
    assert cmk_up.load_playbook(path, {}).phases


def test_the_documented_schema_is_the_one_init_writes() -> None:
    """docs/cmk-up.md shows --init's reference; they drifted apart once."""
    doc = (CMK_DEV / "docs" / "cmk-up.md").read_text()
    shown = doc.split("## The playbook", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    assert shown == cmk_up.INIT_BODY.strip("\n") + "\n"


class _RecordingTab:
    """What a GUI recipe did, without a browser: the choose answers the option's index."""

    def __init__(self) -> None:
        self.done: list[tuple[str, str, str]] = []

    def goto(self, path: str, _narration: str) -> None:
        self.done.append(("goto", path, ""))

    def type(self, selector: str, text: str) -> None:
        self.done.append(("type", selector, text))

    def choose(self, selector: str, label_end: str) -> str:
        self.done.append(("choose", selector, label_end))
        return "1"

    def click(self, selector: str) -> None:
        self.done.append(("click", selector, ""))


def test_bi_recipes_fill_in_the_node_the_playbook_declares() -> None:
    """The forms' default node calls a rule that wants an argument: never leave it."""
    tab = _RecordingTab()
    rule = {
        "pack_id": "p",
        "params": {"arguments": ["SERVICE"]},
        "properties": {"title": "T"},
        "nodes": [{"search": {"type": "service_search"},
                   "action": {"type": "state_of_service", "host_regex": "$HOSTNAME$",
                              "service_regex": "$SERVICE$"}}],
    }  # fmt: skip
    cmk_up.GUI_RECIPES["bi_rule"](cast("cmk_up.DemoTab", tab), "r", rule)
    assert [step for step in tab.done if step[0] in ("type", "choose")] == [
        ("type", "input[name='rule_p_id']", "r"),
        ("type", "input[name='rule_p_title']", "T"),
        ("type", "input[name='rule_p_params_0']", "SERVICE"),
        ("choose", "select[name='rule_p_nodes_1_sel']", "State of a service"),
        ("type", "input[name='rule_p_nodes_1_1_p_host_regex']", "$HOSTNAME$"),
        ("type", "input[name='rule_p_nodes_1_1_p_service_regex']", "$SERVICE$"),
    ]
    tab = _RecordingTab()
    aggregation = {
        "pack_id": "p",
        "groups": {"names": ["G"]},
        "node": {"action": {"type": "call_a_rule", "rule_id": "r",
                            "params": {"arguments": ["$2$$"]}}},
    }  # fmt: skip
    cmk_up.GUI_RECIPES["bi_aggregation"](cast("cmk_up.DemoTab", tab), "a", aggregation)
    assert [step for step in tab.done if step[0] == "choose"] == [
        ("choose", "select[name='aggr_p_node_0_0_sel']", "(p)"),
        ("choose", "select[name='aggr_p_node_0_0_1']", "(r)"),
    ]
    assert ("type", "input[name='aggr_p_node_0_1_0']", "$2$$") in tab.done
    with pytest.raises(cmk_up.DemoError, match="no GUI recipe"):
        cmk_up.GUI_RECIPES["bi_aggregation"](
            cast("cmk_up.DemoTab", _RecordingTab()), "a", {"node": {"action": {"type": "x"}}}
        )


def _spec(tmp_path: Path, text: str) -> cmk_up.SiteSpec:
    (tmp_path / "p.yaml").write_text(text)
    (spec,) = cmk_up.load_playbook(tmp_path / "p.yaml", {}).phases[0].specs
    return spec


Core = dict[tuple[str, str], dict[str, object]]


def _verifier(spec: cmk_up.SiteSpec, answers: list[Core]) -> cmk_up.SiteRunner:
    """A runner whose core answers `answers`, one per poll, the last one for good."""
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec, runner.rows, runner.activated_at = spec, [], 100
    runner.log = cmk_up.Log(verbose=False)
    runner.opts = argparse.Namespace(dry_run=True)
    runner.phase = cast("cmk_up.Phase", SimpleNamespace(name="main"))
    runner.setup, runner.edition = None, "pro"
    runner.demo = cast("cmk_up.Demo", SimpleNamespace(show=lambda *_a, **_k: None))
    polls = iter(answers)
    setattr(runner, "services_of", lambda _names: next(polls, answers[-1]))
    return runner


def _seen(last_check: int = 200) -> dict[str, object]:
    return {"state": 0, "output": "", "checked": True, "last_check": last_check}


def test_a_clustered_service_is_found_on_its_cluster(monkeypatch: pytest.MonkeyPatch) -> None:
    """clustered_services moved DB from the nodes to the cluster: no "not discovered"."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    spec = cmk_up.load_playbook(EXAMPLES / "14-clusters.yaml", {}).phases[0].specs[0]
    load = {**_seen(), "output": "stays on the node"}
    core = {(h, "Load"): load for h in ("db-a", "db-b")} | {("db", "DB"): _seen()}
    assert _verifier(spec, [core]).verify_services(60) == []


def test_verify_does_not_wait_out_the_timeout_for_a_missing_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The grace, not verify_timeout: a service the core lacks is not coming."""
    monkeypatch.setattr(cmk_up, "VERIFY_MISSING_GRACE", 0)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    spec = _spec(tmp_path, "sites: {v300: {hosts: {h1: {services: [{name: A, state: OK}]}}}}")
    started = time.monotonic()
    assert _verifier(spec, [{}]).verify_services(3600) == ["service h1/A: not discovered"]
    assert time.monotonic() - started < 5


def test_a_result_from_before_the_activation_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later phase changed the state: the old, checked result is waited past."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    spec = _spec(tmp_path, "sites: {v300: {hosts: {h1: {services: [{name: A, state: CRIT}]}}}}")
    old, new = {**_seen(50), "state": 0}, {**_seen(150), "state": 2}
    assert _verifier(spec, [{("h1", "A"): old}, {("h1", "A"): new}]).verify_services(60) == []
    assert _verifier(spec, [{("h1", "A"): old}]).verify_services(0) == [
        "service h1/A: not checked again within 0s since the last activation"
    ]


def test_forced_checks_go_to_the_core_that_monitors_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A remote's host is rescheduled through the remote's own lq, one service at a time
    (CMC has no SCHEDULE_FORCED_HOST_SVC_CHECKS), Check_MK for the agent-based ones."""
    spec = _spec(
        tmp_path,
        "sites: {v300: {remotes: [v300_r1], hosts: {"
        "h1: {services: [{name: A, state: OK}]},"
        "h2: {attributes: {site: v300_r1}, services: [{name: A, state: OK}]}}}}",
    )
    runner = _verifier(spec, [{}])
    runner.opts = argparse.Namespace(dry_run=False)
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    fed: dict[str, str] = {}

    def run(self: cmk_up.SudoWriter, _command: str, feed: str = "", **_kw: str) -> str:
        fed[self.site] = feed
        return ""

    monkeypatch.setattr(cmk_up.SudoWriter, "run", run)
    runner.force_checks([("h1", "A"), ("h2", "A")])
    assert sorted(fed) == ["v300", "v300_r1"]
    assert "SCHEDULE_FORCED_SVC_CHECK;h2;Check_MK;" in fed["v300_r1"]
    assert "SCHEDULE_FORCED_SVC_CHECK;h2;A;" in fed["v300_r1"]
    assert "h1" not in fed["v300_r1"]


def test_relations_are_read_again_until_the_core_has_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after an activation the core may still hold the old config."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    spec = _spec(
        tmp_path,
        "sites: {v300: {hosts: {os: {}, ilo: {relations: [{host: os, direction: parent}]}}}}",
    )
    stored = {
        "ilo": [{"kind": "management", "direction": "parent", "host": "os"}],
        "os": [{"kind": "management", "direction": "child", "host": "ilo"}],
    }
    answers = iter([{}, stored])
    runner = _verifier(spec, [{}])
    setattr(runner, "_relations_held", lambda _hosts: next(answers))
    assert runner.verify_relations() == []


def test_a_poll_without_an_answer_keeps_the_previous_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dropped connection is no answer, not "the core has nothing"."""
    monkeypatch.setattr(cmk_up, "VERIFY_MISSING_GRACE", 0)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    spec = _spec(
        tmp_path,
        "sites: {v300: {hosts: {h1: {services: [{name: A, state: OK}, {name: B, state: OK}]}}}}",
    )
    stale = {("h1", "A"): _seen(), ("h1", "B"): _seen(50)}
    fresh = {("h1", "A"): _seen(), ("h1", "B"): _seen()}
    answers = cast("list[Core]", [stale, None, fresh])
    assert _verifier(spec, answers).verify_services(60) == []
    assert _verifier(spec, [stale, {}]).verify_services(60) == [  # an answer, though empty
        "service h1/A: not discovered",
        "service h1/B: not discovered",
    ]


@pytest.mark.parametrize(("options", "calls"), [({"read": True}, 2), ({}, 1)])
def test_a_query_post_is_retried_like_a_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, bool], calls: int
) -> None:
    """Apache closes idle connections after 5 s; a query may be sent again, a write not."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    api = cmk_up.Api(_spec(tmp_path, "sites: {v300: {}}"), cmk_up.Log(), dry_run=False)
    sent: list[str] = []

    def request(method: str, *_a: object, **_k: object) -> object:
        sent.append(method)
        raise requests.ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr(api.session, "request", request)
    with pytest.raises(cmk_up.SiteError):
        api.request_url("POST", "http://localhost/v300", **options)  # type: ignore[arg-type]
    assert len(sent) == calls


def test_a_cloud_site_without_tracing_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """cmk-dev-site only warns about it; cmk-up's "Failed to" rule must not raise."""
    log = cmk_up.Log(verbose=False)
    line = "tracing not configured: Failed to read the TRACE_RECEIVE_PORT for the central site"
    monkeypatch.setattr(log, "run", lambda *_a, **_k: line)
    warned: list[str] = []
    monkeypatch.setattr(log, "warning", warned.append)
    assert cmk_up.dev_site_child("configure", [], log, "configuring", dry_run=False) == line
    assert warned == [f"configuring: {line}"]


@pytest.mark.parametrize(("mode", "discovered"), [("rest", ["h1"]), ("cmk-dev-site", [])])
def test_agent_hosts_are_discovered_over_rest_unless_told(
    tmp_path: Path, mode: str, discovered: list[str]
) -> None:
    """agent_discovery decides who discovers a register_agent host."""
    spec = _spec(
        tmp_path,
        f"defaults: {{agent_discovery: {mode}}}\nsites: {{v300: {{hosts: {{h1: {{register_agent: true}}}}}}}}",
    )
    assert [host.name for host in spec.discovered] == discovered


def test_a_wrong_agent_discovery_is_refused(tmp_path: Path) -> None:
    """Only the two values."""
    with pytest.raises(cmk_up.PlaybookError, match="agent_discovery must be one of"):
        _spec(tmp_path, "defaults: {agent_discovery: cmk}\nsites: {v300: {}}")


def test_host_tag_groups_are_created_and_reverted_after_the_hosts(tmp_path: Path) -> None:
    """One POST per group; the revert removes it once no host uses it."""
    spec = _spec(
        tmp_path,
        "sites: {v300: {host_tag_groups: {env: {title: Environment, tags: {prod: Prod}}}}}",
    )
    runner = _verifier(spec, [{}])
    runner.demo = cast("cmk_up.Demo", SimpleNamespace(gui=lambda *_a: "", show=lambda *_a: None))
    calls: list[tuple[str, str, object]] = []

    def request(method: str, path: str, **options: object) -> SimpleNamespace:
        calls.append((method, path, options.get("payload")))
        return SimpleNamespace(status_code=404 if method == "GET" else 200)

    runner.api = cast("cmk_up.Api", SimpleNamespace(request=request, expect=lambda r, *_a: r))
    runner.apply_host_tag_groups()
    assert calls[-1] == (
        "POST",
        "/domain-types/host_tag_group/collections/all",
        {
            "id": "env",
            "title": "Environment",
            "topic": "Custom",
            "tags": [{"id": "prod", "title": "Prod"}],
        },
    )
    order = cmk_up.Setup._UNDO_ORDER
    assert order.index("host tag group") > order.index("host")
    with pytest.raises(cmk_up.PlaybookError, match="needs tags"):
        _spec(tmp_path, "sites: {v300: {host_tag_groups: {env: {title: E}}}}")


def test_a_rest_error_names_the_field_first() -> None:
    """Checkmk's detail lists every entry; the per-field message is the one worth reading."""
    body = {
        "title": "Bad Request",
        "detail": "These fields have problems: " + "x, " * 200,
        "fields": {"tag_environment": ["unknown tag group"]},
    }
    resp = SimpleNamespace(json=lambda: body)
    assert "unknown tag group" in cmk_up._body(cast("requests.Response", resp))


def test_slow_steps_are_named_only_in_a_slow_site_setup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A site setup within its budget names no step; a slow one names itself, then its slow
    steps, each once; the sudo prompt does not count."""
    monkeypatch.setattr(cmk_up.SETTINGS, "complain", True)
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", None)
    notes: list[tuple[str, str]] = []
    log = cmk_up.Log(ui=cmk_up.PlainUI(color=False))
    monkeypatch.setattr(log.ui, "complaint", lambda text, kind: notes.append((kind, text)))
    clock = iter([0, 1, 6, 10, 100, 101, 106, 106, 107, 120, 200, 203])
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    for second in (False, True):  # 10 s: fine, though the users took 5 s; then 20 s
        with log.timed("site setup", "v300: setting the site up", gate=True):
            with log.timed("creating users", "v300: creating users (2)", 2):
                pass
            if second:  # 1 s: within its budget
                with log.timed("creating hosts", "v300: creating hosts (3)", 3):
                    pass
    with log.timed("creating users", "v300: creating users (1)", 1):
        log.sudo.waited += 2.5  # 3 s, 2.5 of them at the password prompt
    assert notes == [
        (
            "performance",
            "v300: setting the site up should take under 15 seconds but took 20.0 s.",
        ),
        ("performance", "v300: creating users (2) should take a few seconds but took 5.0 s."),
    ]


def test_an_existing_bi_pack_is_put_back_without_its_id() -> None:
    """A pack's GET is a domain object: its fields come from `extensions`, the `id` the PUT
    refuses stays out (SUP-30224-3 run twice with --keep: HTTP 400 'id: Unknown field')."""
    sent: list[tuple[str, object]] = []
    pack = {
        "domainType": "bi_pack",
        "id": "sup",
        "title": "Old",
        "members": {},
        "extensions": {"title": "Old", "contact_groups": [], "public": False},
    }

    def request(method: str, _path: str, **kw: object) -> object:
        sent.append((method, kw.get("payload")))
        # astrein: disable=http-status-literal
        return SimpleNamespace(status_code=200, json=lambda: pack)

    runner = _gui_runner(request)
    runner.spec.bi_config = {"packs": {"sup": {"title": "New", "public": True}}}
    runner.spec.on_conflict = "overwrite"
    runner.apply_bi()
    assert sent[-1] == ("PUT", {"title": "New", "contact_groups": [], "public": True})


@pytest.mark.parametrize(("demo", "shown"), [(None, False), ("hybrid", True)])
def test_the_finished_dialog_is_for_demos_only(
    monkeypatch: pytest.MonkeyPatch, demo: str | None, *, shown: bool
) -> None:
    """A finished playbook says so in a dialog only when it is being presented."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", demo)
    said: list[str] = []
    log = SimpleNamespace(
        browser=SimpleNamespace(finished=lambda *_a: None),
        problem=lambda title, *_a, **_k: said.append(title),
    )
    opts = SimpleNamespace(dry_run=False, verify_only=False, keep=False, playbook=Path("a.yaml"))
    cmk_up.announce_finished(cast("cmk_up.Setup", SimpleNamespace(opts=opts, log=log)), [])
    assert said == (["playbook 'a.yaml' finished"] if shown else [])


def test_a_second_password_prompt_counts_once_as_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A silent start whose timestamp went stale asks again inside prime(): the time at the
    prompt goes into Sudo.waited once, or Log.timed would subtract it twice."""
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    monkeypatch.delenv("SUDO_ASKPASS", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=1))
    ticks = iter(range(0, 1000, 10))
    monkeypatch.setattr(time, "monotonic", lambda: float(next(ticks)))
    sudo = cmk_up.Sudo()
    sudo.primed = sudo.silent = True
    monkeypatch.setattr(sudo, "_validate", lambda _pw: True)
    monkeypatch.setattr(sudo, "_keep_alive", lambda: None)
    log = SimpleNamespace(ui=SimpleNamespace(sudo_password=lambda _attempt: "pw"))
    sudo.prime(cast("cmk_up.Log", log))
    assert (sudo.password, sudo.waited) == ("pw", 10.0)


def test_every_note_is_said_somewhere_and_every_said_one_exists() -> None:
    """COMPLAINTS and the complain("...") calls match; every kind has a colour."""
    source = Path(cmk_up.__file__).read_text(encoding="utf-8")
    said = set(re.findall(r'complain\("(\w+)"\)', source))
    assert said == set(cmk_up.COMPLAINTS)
    assert {kind for kind, _ in cmk_up.COMPLAINTS.values()} <= set(cmk_up.COMPLAINT_KINDS)


def test_a_site_tab_shows_the_outcomes_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Name, link and login, exactly as the outcome box has them."""
    monkeypatch.setattr(cmk_up, "Tail", lambda *_a: SimpleNamespace(stop=lambda: None))

    async def scenario() -> str:
        app = _app(monkeypatch)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app._cu_site_up(
                "v300", "3.0.0p1.pro", "http://localhost/v300/", None, [], (("cmkadmin", "cmk"),)
            )
            await pilot.pause()
            return str(app.query_one(".site-link", Label).render())

    assert asyncio.run(scenario()) == (
        cmk_up.site_banner("v300", "http://localhost/v300/", [("cmkadmin", "cmk")], hint=True).plain
    )
    assert asyncio.run(scenario()).endswith("cmkadmin / cmk) (right-click to copy)")
    bare = cmk_up.site_banner("v300", "u", [])
    assert bare.plain == "open v300 in browser: u"
    assert {Style.parse(str(span.style)).link for span in bare.spans} == {None, "u"}


def test_the_deploy_log_keeps_its_height_and_the_site_log_takes_the_rest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A smaller terminal shrinks the site log only; a drag sizes the deploy box."""
    tall, short = 50, 35
    monkeypatch.setattr(cmk_up, "Tail", lambda *_a: SimpleNamespace(stop=lambda: None))

    async def scenario() -> list[tuple[int, int]]:
        app = _app(monkeypatch)
        async with app.run_test(size=(120, tall)) as pilot:
            monkeypatch.setattr(cmk_up, "deploy_checkout", lambda *_a: (tmp_path, ""))
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, [])
            await pilot.pause()
            app._cu_uncover_deploy("v300")
            app.query_one("#tabs", TabbedContent).active = "site-v300"
            await pilot.pause()
            box = app.query_one("#deploy-box-v300", Collapsible)
            site_log = app.query_one("#site-log-v300", LockingRichLog)
            heights = [(box.size.height, site_log.size.height)]
            await pilot.resize_terminal(120, short)
            await pilot.pause()
            heights.append((box.size.height, site_log.size.height))
            await pilot.mouse_down("#split-v300")
            await pilot.hover("#split-v300", offset=(0, -4))
            await pilot.mouse_up("#split-v300")
            await pilot.pause()
            heights.append((box.size.height, site_log.size.height))
            box.collapsed = True
            await pilot.pause()
            heights.append((box.size.height, site_log.size.height))
            return heights

    (box, log), (box2, log2), (box3, log3), (box4, log4) = asyncio.run(scenario())
    assert box == box2
    assert log - log2 == tall - short
    assert box3 - box2 == log2 - log3 > 0
    assert box4 == 1
    assert log4 > log2


def test_every_user_with_a_password_is_a_login_link(tmp_path: Path) -> None:
    """The REST user first, then the playbook's users with a password who may log in."""
    spec = _spec(
        tmp_path,
        "sites: {v300: {users: {red: {password: pw-red}, robot: {fullname: Robot},"
        " gone: {password: pw-gone, disable_login: true}}}}",
    )
    banner = cmk_up.site_banner("v300", "http://localhost/v300/", cmk_up.site_logins(spec))
    assert banner.plain.endswith("(creds: cmkadmin / cmk, red / pw-red)")
    links = {Style.parse(str(span.style)).link for span in banner.spans}
    form = "http://localhost/v300/check_mk/login.py?_login=1&_username="
    assert links == {  # the URL is the first login's link
        None,
        f"{form}cmkadmin&_password=cmk",
        f"{form}red&_password=pw-red",
    }


def test_a_right_click_on_a_link_copies_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the right button, only on a link."""
    app = _app(monkeypatch)
    copied: list[str] = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    monkeypatch.setattr(app, "notify", lambda *_a, **_k: None)

    def desktop(text: str) -> bool:
        copied.append(text)
        return True

    monkeypatch.setattr(trickkiste_widgets, "desktop_clipboard", desktop)
    link = "http://localhost/v300/check_mk/login.py?_username=cmkadmin&_password=cmk"
    for button, style in ((3, Style(link=link)), (1, Style(link=link)), (3, Style(bold=True))):
        app._frame_mouse_down(
            events.MouseDown(
                None, 0, 0, 0, 0, button, shift=False, meta=False, ctrl=False, style=style
            )
        )
    assert copied == [link, link]  # the terminal's clipboard and the desktop's


@pytest.mark.parametrize(
    ("env", "tools", "argv"),
    [
        ({"WAYLAND_DISPLAY": "w", "DISPLAY": ":0"}, {"wl-copy", "xclip"}, ["wl-copy"]),
        (
            {"WAYLAND_DISPLAY": "w", "DISPLAY": ":0"},
            {"xclip"},
            ["xclip", "-selection", "clipboard"],
        ),
        ({}, {"wl-copy", "xclip"}, None),
    ],
)
def test_the_desktop_clipboard_tool_fits_the_display(
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    tools: set[str],
    argv: list[str] | None,
) -> None:
    """wl-copy on Wayland, xclip on X11 (or XWayland), nothing without a display."""
    for var in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    monkeypatch.setattr(shutil, "which", lambda name: name if name in tools else None)
    ran: list[list[str]] = []

    def run(cmd: list[str], **kw: object) -> object:
        ran.append(list(cmd))
        assert kw["input"] == b"x"
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    assert trickkiste_widgets.desktop_clipboard("x") is (argv is not None)
    assert ran == ([argv] if argv else [])


@pytest.mark.parametrize("keep", [True, False])
def test_a_stopped_run_asks_before_it_reverts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keep: bool,
) -> None:
    """keep broken state: no revert, the screen stays; revert and quit: no pause after it."""
    path = _playbook(tmp_path / "a.yaml", "sites: {v300: {}}\n")
    opts = _opts(path)
    log = cmk_up.Log(verbose=False)
    asked: list[tuple[str, str]] = []

    def ask(_title: str, _question: str, yes: str, no: str) -> bool:
        asked.append((yes, no))
        return keep

    monkeypatch.setattr(log, "ask", ask)
    monkeypatch.setattr(log.ui, "can_ask", lambda: True)
    reverted: list[bool] = []

    class FakeSetup:
        def __init__(self, *_args: object) -> None:
            self.opts, self.log = opts, log

        def __enter__(self) -> FakeSetup:
            return self

        def __exit__(self, *_exc: object) -> None:
            reverted.append(not opts.keep)

        def _journaled(self) -> bool:
            return True

    def fail(*_args: object) -> None:
        raise cmk_up.SiteError("connecting v300_r1 to v300 failed (rc=1)")

    monkeypatch.setattr(cmk_up, "Setup", FakeSetup)
    monkeypatch.setattr(cmk_up, "run_stages", fail)
    plan = cast("cmk_up.SetupPlan", SimpleNamespace())
    inventory = cmk_up.Inventory(versions=[], sites={})
    prepared = cmk_up.Prepared(cmk_up.load_playbook(path, {}), [], {}, inventory, plan)
    monkeypatch.setattr(cmk_up, "planned_items", lambda *_a: [])
    code, _rows = cmk_up._run(opts, log, prepared, [], report=False)
    assert code == cmk_up.EXIT_SITE
    assert asked == [("keep broken state", "revert and quit")]
    assert reverted == [not keep]
    assert opts.pause is keep


@pytest.mark.parametrize(("dry_run", "tty"), [(True, True), (False, False)])
def test_a_stopped_run_asks_nobody_in_a_dry_run_or_without_a_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dry_run: bool,
    tty: bool,
) -> None:
    """Nothing stands after a dry run, nobody answers without a terminal: warn_stopped says it."""
    opts = _opts(_playbook(tmp_path / "a.yaml", "sites: {v300: {}}\n"), *["--dry-run"][:dry_run])
    log = cmk_up.Log(verbose=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(log, "ask", lambda *_a, **_k: pytest.fail("asked"))
    setup = cast("cmk_up.Setup", SimpleNamespace(opts=opts, log=log, _journaled=lambda: True))
    assert not cmk_up.ask_keep(setup, "failed", cmk_up.EXIT_SITE)
    assert (opts.keep, opts.pause) == (False, True)


def test_a_failed_deploy_turns_the_button_red_until_the_next_press(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-zero on its own is a failure, a stop() is not; the end line passes it on."""
    sink: list[str] = []
    failing = cmk_up.Watcher(tmp_path, "v300", lambda _s, line: sink.append(line), [["false"]])
    failing._thread.join(timeout=20)
    stopped = cmk_up.Watcher(
        tmp_path, "v300", lambda _s, line: sink.append(line), [["sleep", "30"]]
    )
    time.sleep(0.5)
    stopped.stop()
    stopped._thread.join(timeout=20)
    assert (failing.failed, stopped.failed) == (True, False)

    async def scenario() -> list[tuple[bool, bool]]:
        labels: list[tuple[bool, bool]] = []
        app = _app(monkeypatch)
        monkeypatch.setattr(
            app,
            "_cu_deploy_label",
            lambda _site, *, running, failed=False: labels.append((running, failed)),
        )
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            window = cmk_up._SiteWindow("v300", "3.0.0p1.pro", [], None, watcher=failing)
            app._cu_sites["v300"] = window
            app._cu_tail_line("v300", "deploy", f"{cmk_up.WATCHER_ENDED} (rc=1)")
            window.checkout = tmp_path
            window.tail = cast("cmk_up.Tail", SimpleNamespace(stop=lambda: None))  # the site is up
            monkeypatch.setattr(app, "run_worker", lambda *_a, **_k: None)
            app._cu_toggle_deploy(window)
        return labels

    assert asyncio.run(scenario()) == [(False, True), (False, False)]


def test_preset_vanilla_leaves_out_the_developer_extras(tmp_path: Path) -> None:
    """No default host, no built-in profile; an unknown preset is refused."""
    path = _playbook(
        tmp_path / "a.yaml",
        "sites: {v300: {}, v301: {preset: vanilla}, v302: {preset: vanilla, hosts: {h1: {}}}}\n",
    )
    dev, vanilla, given = cmk_up.load_playbook(path, {}).phases[0].specs
    assert (dev.preset, [h.name for h in dev.hosts]) == ("development", ["v300"])
    assert dev.user_profile
    assert (vanilla.preset, vanilla.hosts, vanilla.user_profile) == ("vanilla", [], {})
    assert [h.name for h in given.hosts] == ["h1"]
    with pytest.raises(cmk_up.PlaybookError, match="preset must be one of development, vanilla"):
        cmk_up.load_playbook(_playbook(tmp_path / "b.yaml", "sites: {v300: {preset: x}}\n"), {})


@pytest.mark.parametrize("preset", ["development", "vanilla"])
def test_a_preset_decides_the_setup_steps_of_a_created_site(
    monkeypatch: pytest.MonkeyPatch, preset: str
) -> None:
    """development: cmk-dev-site's configure and the language step, both forecast;
    vanilla: the playbook's omd config only (LIVESTATUS_TCP on a remote), no language."""
    calls: list[str] = []
    monkeypatch.setattr(
        cmk_up, "dev_site_child", lambda step, *_a, **_k: calls.append(f"cmk-dev-site {step}")
    )
    spec = cmk_up.SiteSpec("v300", "", "cmkadmin", "cmk", "", "", "", 1, preset=preset)
    spec.omd_config = {"CORE": "nagios"}
    central = cmk_up.SiteStep(spec, None, None)
    remote = cmk_up.SiteStep(replace(spec, name="v300_r1", omd_config={}), None, None, "v300")
    rows: list[tuple[str, str, str]] = []
    setup = SimpleNamespace(
        opts=SimpleNamespace(dry_run=True),
        log=SimpleNamespace(warning=lambda _t: None),
        plan=SimpleNamespace(to_create=lambda: [remote, central]),
        created_sites=[],
        sudo=lambda *cmd, **_kw: calls.append(" ".join(cmd)),
        record=lambda _site, kind, ident, *rest: rows.append((kind, ident, rest[-1])),
        _version_dir=lambda _step: "3.0.0p1.pro",
        prime_sudo=lambda: None,
        connect_remotes=lambda: None,
    )
    for name in ("configure_site", "configure_vanilla", "set_language"):
        setattr(setup, name, getattr(cmk_up.Setup, name).__get__(setup))
    cmk_up.Setup.create_sites(cast("cmk_up.Setup", setup))
    configured = [c for c in calls if "config" in c or "language" in c or "configure" in c]
    boxes = cmk_up._Forecast(verify=False)
    boxes.created(cast("cmk_up.SetupPlan", setup.plan))
    languages = [key for key, _ in boxes.items if key[-1].endswith("language")]
    if preset == "development":
        assert configured == [
            "cmk-dev-site configure",
            "cmk-dev-site configure",
            "cmk-dev-site language",
            "cmk-dev-site language",
        ]
        assert [key[-1] for key in languages] == ["v300_r1 language", "v300 language"]
    else:
        assert configured == [
            "omd config v300_r1 set LIVESTATUS_TCP on",
            "omd config v300 set CORE nagios",
        ]
        assert ("site config", "v300", "CORE=nagios") in rows
        assert languages == []


def test_a_failing_vanilla_omd_config_is_a_warning() -> None:
    """As on the development path: recorded as failed, the run goes on."""

    def sudo(*_cmd: str, what: str) -> None:
        raise cmk_up.CmkUpError(f"{what} failed (rc=1)")

    rows: list[str] = []
    spec = cmk_up.SiteSpec("v300", "", "cmkadmin", "cmk", "", "", "", 1, preset="vanilla")
    spec.omd_config = {"NOPE": "x"}
    setup = SimpleNamespace(
        sudo=sudo,
        log=SimpleNamespace(warning=lambda _t: None),
        record=lambda _site, _kind, _ident, action, *_a: rows.append(action),
    )
    cmk_up.Setup.configure_vanilla(cast("cmk_up.Setup", setup), cmk_up.SiteStep(spec, None, None))
    assert rows == ["failed"]


@pytest.mark.parametrize(
    ("given", "taken"),
    [([], "off"), (["--deploy"], "yes"), (["--deploy=no"], "off"), (["--deploy=watch"], "watch")],
)
def test_deploy_option(monkeypatch: pytest.MonkeyPatch, given: list[str], taken: str) -> None:
    """A bare --deploy deploys once, 'no' is 'off'."""
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    cmk_up.apply_config(cmk_up.parse_args(["x.yaml", *given]), {})
    assert cmk_up.SETTINGS.deploy == taken


@pytest.mark.parametrize(
    ("mode", "window", "ready", "rc", "rows"),
    [
        ("off", False, True, 0, []),
        ("watch", True, True, 0, []),
        ("yes", False, True, 0, [("deployed", "from /co")]),
        ("watch", False, True, 0, [("deployed", "from /co")]),
        ("yes", False, True, 1, [("failed", "deploying v300 failed (rc=1)")]),
        ("yes", False, False, 0, [("failed", "cmk-dev-deploy is not set up - see above")]),
    ],
)
def test_deploy_once(
    *,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    window: bool,
    ready: bool,
    rc: int,
    rows: list[tuple[str, str]],
) -> None:
    """--deploy=yes runs one cmk-dev-deploy per site; watch leaves it to a site window."""
    monkeypatch.setattr(cmk_up.SETTINGS, "deploy", mode)
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _v, _w=None: (Path("/co"), ""))
    monkeypatch.setattr(cmk_up, "deploy_ready", lambda _site: ready)
    monkeypatch.setattr(cmk_up, "deploy_setup", lambda *_a: False)
    ran: list[list[str]] = []

    def run(cmd: list[str], _name: str, what: str, **_kw: object) -> str:
        ran.append(cmd)
        if rc:
            raise cmk_up.CmkUpError(f"{what} failed (rc={rc})")
        return ""

    log = SimpleNamespace(ui=SimpleNamespace(has_site_windows=window), run=run)
    setup = SimpleNamespace(
        log=log,
        deployed=set(),
        opts=SimpleNamespace(dry_run=False),
        inventory=SimpleNamespace(sites={"v300": "3.0.0-2026.11.03.pro"}),
        prime_sudo=lambda: None,
    )
    recorded: list[tuple[str, str]] = []
    runner = SimpleNamespace(
        spec=SimpleNamespace(name="v300", checkout=None),
        record=lambda _kind, _site, action, note: recorded.append((action, note)),
    )
    for _ in range(2):  # a second phase deploys nothing
        cmk_up._deploy_once(cast("cmk_up.SiteRunner", runner), cast("cmk_up.Setup", setup))
    assert recorded == rows
    assert ran == (
        [
            [
                "env",
                "-C",
                "/co",
                "PYTHONUNBUFFERED=1",
                *cmk_up.deploy_argvs(Path("/co"), "v300", full=True, watch=False)[0],
            ]
        ]
        if rows and ready
        else []
    )


@pytest.mark.parametrize(
    ("cli", "yaml", "config", "taken"),
    [
        ([], "", {}, "off"),
        ([], "deploy: yes\n", {}, "yes"),  # YAML's yes is true
        ([], "deploy: no\n", {"deploy": "watch"}, "off"),
        ([], "", {"deploy": "watch"}, "watch"),
        (["--deploy=watch"], "deploy: yes\n", {}, "watch"),
        (["--verify-only"], "deploy: yes\n", {}, "off"),  # nothing built, nothing deployed
        (["--verify-only", "--deploy=watch"], "", {}, "off"),
    ],
)
def test_deploy_layers(
    *,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli: list[str],
    yaml: str,
    config: dict[str, str],
    taken: str,
) -> None:
    """Command line > playbook > config file > off."""
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    path = _playbook(tmp_path / "a.yaml", yaml + "sites: {v300: {}}\n")
    opts = cmk_up.parse_args([str(path), "--no-alert", "--dry-run", *cli])
    opts.playbook = path
    cmk_up.apply_config(opts, config)

    def stop(*_a: object) -> NoReturn:  # the layers are applied: no plan needed
        raise StopIteration

    monkeypatch.setattr(cmk_up, "_trimmed_phases", stop)
    with pytest.raises(StopIteration):
        cmk_up.prepare(opts, cmk_up.Log())
    assert cmk_up.SETTINGS.deploy == taken


def test_deploy_in_the_config_file_is_checked(tmp_path: Path) -> None:
    """A config file's deploy takes DEPLOY_CHOICES only."""
    path = tmp_path / "cmk-up.toml"
    path.write_text('deploy = "maybe"\n')

    def fail(message: str) -> NoReturn:
        raise SystemExit(message)

    with pytest.raises(SystemExit, match="'deploy' must be one of yes, watch, no, off"):
        cmk_up.read_config(path, fail)


def test_the_textual_ui_keeps_its_docstring() -> None:
    """A class attribute above the docstring turns it into a plain string."""
    assert cmk_up.TextualUI.__doc__
    assert cmk_up.TextualUI.has_site_windows


def test_a_script_is_callable_from_snippets(tmp_path: Path) -> None:
    """`script:`'s public names join every snippet, its modules and _names do not."""
    text = (
        "script: |\n"
        "  import math as _m\n"
        "  import json\n"
        "  def host(n):\n"
        "      return f'h{n}'\n"
        "sites:\n"
        "  v300:\n"
        "    hosts: '{host(n): {} for n in range(2)}'\n"
    )
    (spec,) = cmk_up.load_playbook(_playbook(tmp_path / "a.yaml", text), {}).phases[0].specs
    assert [h.name for h in spec.hosts] == ["h0", "h1"]


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("def random_state(): pass\n", "random_state would hide a snippet name or alias"),
        ("def hg(): pass\n", "hg would hide"),
        ("x = 1\ny = 1 / 0\n", r"script, line 2: ZeroDivisionError.*\n    y = 1 / 0"),
    ],
)
def test_a_script_is_checked(tmp_path: Path, script: str, message: str) -> None:
    """No hiding a snippet name or an import alias; a failure names its line."""
    (tmp_path / "hg.py").write_text("")
    body = "\n".join(f"  {line}" for line in script.splitlines())
    text = f"imports: {{hg: ./hg.py}}\nscript: |\n{body}\nsites: {{v300: {{}}}}\n"
    with pytest.raises(cmk_up.PlaybookError, match=message):
        cmk_up.load_playbook(_playbook(tmp_path / "a.yaml", text), {})


def test_unmanaged_sites_get_a_window_without_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every installed site has a tab; those the playbook does not manage get no logins."""
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    shown: list[tuple[object, ...]] = []
    log = SimpleNamespace(
        ui=SimpleNamespace(has_site_windows=True),
        site_up=lambda *args, **kw: shown.append((*args, *kw.values())),
        site_down=lambda site: shown.append(("down", site)),
    )
    monkeypatch.setattr(cmk_up, "site_running", lambda site: site != "v240")
    setup = SimpleNamespace(
        log=log,
        opts=SimpleNamespace(dry_run=False),
        plan=SimpleNamespace(sites=[SimpleNamespace(name="v300")]),
        inventory=SimpleNamespace(
            sites={"v300": "3.0.0p1.pro", "v250": "2.5.0p1.pro", "v240": "2.4.0p1.cee"}
        ),
    )
    cmk_up.show_unmanaged(cast("cmk_up.Setup", setup))
    assert shown == [
        ("v240", "2.4.0p1.cee", "http://localhost/v240/"),
        ("down", "v240"),  # a stopped one: its tab says so, its button omd start
        ("v250", "2.5.0p1.pro", "http://localhost/v250/"),
    ]
    before, setup.opts.dry_run = list(shown), True
    cmk_up.show_unmanaged(cast("cmk_up.Setup", setup))
    assert shown == before


def test_a_pause_applies_requests_then_goes_on() -> None:
    """The worker's pause runs what the app asked for, and only then waits again."""
    app = SimpleNamespace(call_from_thread=lambda *_a, **_k: None, begin_pause=None, end_pause=None)
    ui = cmk_up.TextualUI(cast("cmk_up.CmkUpApp", app))
    applied: list[cmk_up.ApplyRequest] = []
    ui.on_request = applied.append
    paused = threading.Thread(target=ui.pause, args=("setup", "finish"), kwargs={"final": True})
    paused.start()
    request = cmk_up.ApplyRequest((Path("b.yaml"),), "skip")
    ui.request(request)
    for _ in range(50):
        if applied:
            break
        time.sleep(0.02)
    still_paused = paused.is_alive()
    ui.resume()
    paused.join(timeout=2)
    assert (applied, still_paused, paused.is_alive()) == ([request], True, False)


def test_apply_playbooks_runs_without_pauses_and_keeps_the_revert_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The added playbook is built and applied, pauses off; its sites join the plan, and a
    broken one is a dialog, not the end of the session."""
    ran: list[str] = []
    monkeypatch.setattr(
        cmk_up.Inventory,
        "discover",
        staticmethod(lambda: SimpleNamespace(versions={}, sites={"v300": "3.0.0p1.pro"})),
    )
    monkeypatch.setattr(
        cmk_up.SetupPlan,
        "build",
        classmethod(
            lambda _cls, _v, specs, _i: cmk_up.SetupPlan(
                {}, {}, [cmk_up.SiteStep(s, None, "x") for s in specs]
            )
        ),
    )
    monkeypatch.setattr(cmk_up, "planned_items", lambda *_a: [])
    monkeypatch.setattr(
        cmk_up,
        "_build_stage",
        lambda _pb, setup, *_a: ran.append(
            f"build pause={setup.opts.pause} verify={setup.opts.verify}"
        ),
    )
    monkeypatch.setattr(cmk_up, "_run_phase", lambda phase, *_a: ran.append(f"phase {phase.name}"))
    monkeypatch.setattr(cmk_up, "run_tour", lambda *_a: None)
    problems: list[str] = []
    log = SimpleNamespace(
        head=lambda _t: None,
        planned=lambda _i: None,
        good=lambda _t: None,
        error=lambda _t: None,
        warning=lambda _t: None,
        info=lambda _t: None,
        status=lambda _t: None,
        stop_status=lambda: None,
        problem=lambda title, *_a, **_k: problems.append(title),
    )
    old = cmk_up.SetupPlan(
        {}, {}, [cmk_up.SiteStep(cmk_up.SiteSpec("v250", "", "", "", "", "", "", 1), None, "y")]
    )
    opts = cmk_up.parse_args(["x.yaml", "--no-alert"])
    opts.pause, opts.verify = True, False
    setup = SimpleNamespace(log=log, opts=opts, plan=old)
    shown_with: list[object] = []
    monkeypatch.setattr(cmk_up, "warn_problems", lambda *a: shown_with.append(a[-1]))
    warned = [1, 0, 0]  # run_stages' count: what it showed already is not shown again
    good = _playbook(tmp_path / "b.yaml", "sites: {v300: {}}\n")
    request = cmk_up.ApplyRequest((good,), "overwrite", verify=True)
    cmk_up.apply_playbooks(request, cast("cmk_up.Setup", setup), [], [], warned)
    assert shown_with == [warned] and shown_with[0] is warned
    assert ran == ["build pause=False verify=True", "phase main"]
    assert (setup.opts.pause, setup.opts.verify) == (True, False)
    assert [step.name for step in setup.plan.sites] == ["v250", "v300"]
    assert cmk_up.recent_playbooks() == [str(good.resolve())]
    broken = _playbook(tmp_path / "c.yaml", "sites: {v300: {nope: 1}}\n")
    cmk_up.apply_playbooks(
        cmk_up.ApplyRequest((broken,), "skip"), cast("cmk_up.Setup", setup), [], [], warned
    )
    assert problems == ["c.yaml not applied"]
    assert (setup.opts.pause, [step.name for step in setup.plan.sites]) == (True, ["v250", "v300"])


def test_add_opens_its_dialog_only_while_paused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """a (or the Status box's + add) asks for a playbook at a pause, and hands it on."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)
    extra = _playbook(tmp_path / "b.yaml", "sites: {v300: {}}\n")

    async def scenario() -> tuple[bool, bool, list[cmk_up.ApplyRequest]]:
        app = cmk_up.CmkUpApp(opts)
        sent: list[cmk_up.ApplyRequest] = []
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            monkeypatch.setattr(app.ui, "request", sent.append)
            await pilot.press("a")
            await pilot.pause()
            unpaused = isinstance(app.screen, cmk_up.AddScreen)
            app._cu_paused, app._cu_finished = True, False
            await pilot.press("a")
            await pilot.pause()
            paused = isinstance(app.screen, cmk_up.AddScreen)
            app.screen.query_one("#add-path", Input).value = str(extra)
            await pilot.click("#add-ok")
            await pilot.pause()
        return unpaused, paused, sent

    unpaused, paused, sent = asyncio.run(scenario())
    assert (unpaused, paused) == (False, True)
    assert sent == [cmk_up.ApplyRequest((extra,), "skip", verify=False)]


def test_an_added_playbook_obeys_the_session_s_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--no-privileged: a site it would create is skipped, not attempted; --only-site
    narrows an added playbook too, --phase only the run's own."""
    monkeypatch.setattr(
        cmk_up.Inventory,
        "discover",
        staticmethod(lambda: cmk_up.Inventory(versions=[], sites={"v300": "3.0.0p1.pro"})),
    )
    monkeypatch.setattr(cmk_up, "planned_items", lambda *_a: [])
    monkeypatch.setattr(cmk_up, "_build_stage", lambda *_a: None)
    monkeypatch.setattr(cmk_up, "run_tour", lambda *_a: None)
    monkeypatch.setattr(cmk_up, "warn_problems", lambda *_a: None)
    ran: list[str] = []
    monkeypatch.setattr(
        cmk_up,
        "_run_phase",
        lambda phase, *_a: ran.append(f"{phase.name}: " + ",".join(s.name for s in phase.specs)),
    )
    rows: list[cmk_up.Row] = []
    log = SimpleNamespace(
        head=lambda _t: None,
        planned=lambda _i: None,
        good=lambda _t: None,
        error=lambda _t: None,
        warning=lambda _t: None,
        info=lambda _t: None,
        status=lambda _t: None,
        stop_status=lambda: None,
        row=lambda _r: None,
        problem=lambda *_a, **_k: None,
    )
    opts = cmk_up.parse_args(["x.yaml", "--no-alert", "--no-privileged", "--phase", "b"])
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", False)
    setup = SimpleNamespace(log=log, opts=opts, plan=cmk_up.SetupPlan({}, {}, []))
    text = "phases:\n  - {name: a, sites: {v300: {}, v399: {}}}\n  - {name: b, sites: {v300: {}}}\n"
    path = _playbook(tmp_path / "p.yaml", text)
    cmk_up.apply_playbooks(
        cmk_up.ApplyRequest((path,), "skip"), cast("cmk_up.Setup", setup), rows, [], [0, 0, 0]
    )
    cmk_up.apply_playbooks(
        cmk_up.ApplyRequest((path,), "skip", own=True),
        cast("cmk_up.Setup", setup),
        rows,
        [],
        [0, 0, 0],
    )
    assert ran == ["a: v300,v399", "b: v300", "b: v300"]
    assert ("site", "v399", "skipped") in [(r.kind, r.ident, r.action) for r in rows]


def test_a_changed_playbook_is_shown_at_a_pause_and_applied(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An edit to a loaded file: its diff in a dialog at the pause; apply re-runs the
    playbook (overwrite by default), and the new text counts as seen."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    path = _playbook(tmp_path / "a.yaml", "sites: {v300: {}}\n")
    monkeypatch.setattr(cmk_up, "PLAYBOOK_FILES", {path})
    opts = cmk_up.parse_args([str(path), "--no-alert"])
    opts.playbook = path

    async def scenario() -> tuple[bool, bool, list[cmk_up.ApplyRequest], dict[Path, str]]:
        app = cmk_up.CmkUpApp(opts)
        sent: list[cmk_up.ApplyRequest] = []
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            monkeypatch.setattr(app.ui, "request", sent.append)
            app._cu_paused, app._cu_finished = False, False
            path.write_text("sites: {v300: {hosts: {h1: {}}}}\n")
            app._cu_watch_playbook()
            await pilot.pause()
            early = isinstance(app.screen, cmk_up.ChangesScreen)
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            shown = isinstance(app.screen, cmk_up.ChangesScreen) and "+host h1" in str(
                app.screen.query_one("#changes-summary", Static).content
            )
            await pilot.click("#changes-apply")
            await pilot.pause()
            return early, shown, sent, app._cu_watched

    early, shown, sent, watched = asyncio.run(scenario())
    assert (early, shown) == (False, True)
    assert sent == [cmk_up.ApplyRequest((path,), "overwrite", verify=False, own=True)]
    assert watched == {path: "sites: {v300: {hosts: {h1: {}}}}\n"}


def test_a_change_waits_for_the_final_pause_and_goes_when_undone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Between phases nothing is offered (later phases would undo it); an edit undone before
    the final pause is no change; a file the re-applied version reads anew is watched."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    path = _playbook(tmp_path / "a.yaml", "sites: {v300: {}}\n")
    monkeypatch.setattr(cmk_up, "PLAYBOOK_FILES", {path})
    opts = cmk_up.parse_args([str(path), "--no-alert"])
    opts.playbook = path

    async def scenario() -> tuple[bool, dict[Path, str], bool, set[Path]]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            monkeypatch.setattr(app.ui, "request", lambda _r: None)
            app._cu_finished = False
            path.write_text("sites: {v301: {}}\n")
            app._cu_watch_playbook()
            app.begin_pause("phase 'a' done", final=False)
            await pilot.pause()
            between = isinstance(app.screen, cmk_up.ChangesScreen)
            path.write_text("sites: {v300: {}}\n")
            app._cu_watch_playbook()
            undone = dict(app._cu_changed)
            app.end_pause()
            path.write_text("include: [b.yaml]\nsites: {v300: {}}\n")
            app._cu_watch_playbook()
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            final = isinstance(app.screen, cmk_up.ChangesScreen)
            await pilot.click("#changes-apply")
            await pilot.pause()
            included = _playbook(tmp_path / "b.yaml", "defaults: {seed: 1}\n")
            cmk_up.PLAYBOOK_FILES.add(included)  # what the apply's load read
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            return between, undone, final, set(app._cu_watched)

    between, undone, final, watched = asyncio.run(scenario())
    assert (between, undone, final) == (False, {}, True)
    assert watched == {path, tmp_path / "b.yaml"}


def test_the_add_dialog_browses_from_the_working_directory_and_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The tree starts at the working directory, not at the playbook's folder; ⬆ goes up;
    folders and YAML files only, hidden ones aside."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    here = tmp_path / "work"
    for name in ("sub/a.yaml", "b.yml", "notes.txt", ".hidden/c.yaml"):
        (here / name).parent.mkdir(parents=True, exist_ok=True)
        (here / name).write_text("")
    monkeypatch.chdir(here)
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> tuple[Path, list[str], Path]:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            app._cu_paused, app._cu_finished = True, False
            await pilot.press("a")
            await pilot.pause()
            tree = app.screen.query_one("#add-tree", cmk_up._YamlTree)
            start = Path(tree.path)
            shown = sorted(p.name for p in tree.filter_paths(here.iterdir()))
            await pilot.click("#add-up")
            await pilot.pause()
            return start, shown, Path(tree.path)

    assert asyncio.run(scenario()) == (here, ["b.yml", "sub"], tmp_path)


def test_applying_a_change_holds_a_running_deploy_and_resumes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """While cmk-dev-deploy runs the dialog says it is not stopped by itself; held, it stops
    for the apply and watches again (no --full) once the worker pauses again."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    class FakeWatcher:
        stopped = False
        ended = False  # a deploy line arriving meanwhile asks (`_cu_tail_line`)

        def alive(self) -> bool:
            return not self.stopped

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (Path("/co"), ""))
    path = _playbook(tmp_path / "a.yaml", "sites: {v300: {}}\n")
    monkeypatch.setattr(cmk_up, "PLAYBOOK_FILES", {path})
    opts = cmk_up.parse_args([str(path), "--no-alert"])
    opts.playbook = path

    async def scenario() -> tuple[bool, bool, int, list[tuple[str, bool, bool]]]:
        app = cmk_up.CmkUpApp(opts)
        sent: list[cmk_up.ApplyRequest] = []
        resumed: list[tuple[str, bool, bool]] = []
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            watcher = FakeWatcher()
            app._cu_sites["v300"].watcher = cast("cmk_up.Watcher", watcher)
            monkeypatch.setattr(app.ui, "request", sent.append)
            monkeypatch.setattr(
                app,
                "_cu_deploy_go",
                lambda site, *, full, watch, **_kw: resumed.append((site, full, watch)),
            )
            app._cu_paused, app._cu_final_pause, app._cu_finished = True, True, False
            path.write_text("sites: {v300: {hosts: {h1: {}}}}\n")
            app._cu_watch_playbook()
            await pilot.pause()
            warned = bool(app.screen.query("#changes-deploying"))
            await pilot.click("#changes-apply")
            await pilot.pause()
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            return warned, watcher.stopped, len(sent), resumed

    assert asyncio.run(scenario()) == (True, True, 1, [("v300", False, True)])


def test_a_held_deploy_goes_on_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """Held while watching: watches again; held as one deploy: one deploy; started by hand
    meanwhile, or its site down: left alone."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)
    alive = SimpleNamespace(alive=lambda: True, stop=lambda: None)
    tail = SimpleNamespace(alive=lambda: True, stop=lambda: None)

    async def scenario() -> list[tuple[str, bool]]:
        app = cmk_up.CmkUpApp(opts)
        started: list[tuple[str, bool]] = []
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            monkeypatch.setattr(
                app, "_cu_deploy_go", lambda site, *, watch, **_kw: started.append((site, watch))
            )
            app._cu_sites = {
                name: cast(
                    "cmk_up._SiteWindow",
                    SimpleNamespace(tail=tail, watcher=watcher, deploy_state=""),
                )
                for name, tail, watcher in (
                    ("watching", tail, None),
                    ("once", tail, None),
                    ("by_hand", tail, alive),
                    ("down", None, None),
                )
            }
            app._cu_held = {"watching": True, "once": False, "by_hand": True, "down": True}
            app._cu_resume_held()
        return started

    assert asyncio.run(scenario()) == [("once", False), ("watching", True)]


def test_the_change_summary_says_what_a_rerun_does() -> None:
    """Rules by id, hosts by name, a generator as a whole, a version refused, a dropped
    object left standing; the dialog shows it above the diff."""
    old = (
        "sites:\n  v300:\n    version: '3.0'\n    hosts: {h1: {}, h2: {}}\n"
        "    rules: [{id: a, ruleset: x, value: 1}]\n  v301: {hosts: 'gen(1)'}\n"
    )
    new = (
        "sites:\n  v300:\n    version: '2.4'\n    hosts: {h1: {}, h3: {}}\n"
        "    rules: [{id: a, ruleset: x, value: 2}, {id: b, ruleset: x, value: 1}]\n"
        "  v301: {hosts: 'gen(2)'}\n"
    )
    assert cmk_up.change_summary(old, new) == [
        ("v300", "✓", "+host h3"),
        ("v300", "-", "host h2 dropped - stays until the revert"),
        ("v300", "✓", "+rule b"),
        ("v300", "✓", "~rule a"),
        ("v300", "✗", "version changed - a standing site keeps its own: refused"),
        ("v301", "✓", "~hosts (a generator)"),
    ]
    assert cmk_up.change_summary("sites: {v300: {}}", "sites: [")[0][:2] == ("playbook", "✗")
    assert "v300  ✓ +host h3" in cmk_up.summary_text(cmk_up.change_summary(old, new)).plain


def test_the_change_summary_survives_odd_playbooks_and_misses_nothing() -> None:
    """A phase's sites as a generator, a half-typed site, a phase's actions and tour, the
    top-level tour: each says something, and nothing raises."""
    old = (
        "phases:\n"
        "  - {name: a, sites: 'gen(1)'}\n"
        "  - {name: b, actions: [bi_state], sites: {v300: {}}}\n"
        "tour: [{shot: x}]\n"
    )
    new = (
        "phases:\n"
        "  - {name: a, sites: 'gen(2)'}\n"
        "  - {name: b, actions: [], tour: [{shot: y}], sites: {v300: [half]}}\n"
        "  - {name: c, sites: {v301: {}}}\n"
        "tour: [{shot: z}]\n"
    )
    assert cmk_up.change_summary(old, new) == [
        ("b/v300", "✗", "not a mapping - the playbook would not load"),
        ("c/v301", "+", "new site - created"),
        ("phase a", "✓", "~sites (a generator)"),
        ("phase b", "✓", "~actions"),
        ("phase b", "✓", "~tour"),
        ("phase c", "+", "new phase - runs"),
        ("playbook", "✓", "~tour"),
    ]
    assert cmk_up.change_summary("sites: 'g(1)'\n", "sites: 'g(2)'\n") == [
        ("playbook", "✓", "~sites (a generator)")
    ]


def test_the_changes_dialog_names_the_file_a_change_is_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A change in an include is not the playbook's: its lines carry the file's name."""
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    path = _playbook(tmp_path / "a.yaml", "include: [b.yaml]\nsites: {v300: {}}\n")
    included = _playbook(tmp_path / "b.yaml", "defaults: {seed: 1}\n")
    monkeypatch.setattr(cmk_up, "PLAYBOOK_FILES", {path, included})
    opts = cmk_up.parse_args([str(path), "--no-alert"])
    opts.playbook = path

    async def scenario() -> str:
        app = cmk_up.CmkUpApp(opts)
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            app._cu_finished = False
            included.write_text("defaults: {seed: 1}\ndemo: full\n")
            app._cu_watch_playbook()
            app.begin_pause("everything is up", final=True)
            await pilot.pause()
            return str(app.screen.query_one("#changes-summary", Static).content)

    assert "b.yaml: playbook  ⚠ demo changed" in asyncio.run(scenario())


def test_a_failed_start_is_tried_once_more_on_an_empty_tmp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stunnel's stale socket in a kept tmpfs: stop, umount, start - unless protected; the
    finding only when the second start worked."""
    setup = object.__new__(cmk_up.Setup)
    step = SimpleNamespace(name="v300", exists_on="3.0.0p1.pro", spec=None)
    setup.plan = cast("cmk_up.SetupPlan", SimpleNamespace(sites=[step]))
    setup.opts = argparse.Namespace(dry_run=True)
    setup.log, setup.created_sites, setup.started_sites = cmk_up.Log(verbose=False), [], []
    monkeypatch.setattr(setup, "_answers", lambda _spec: False)
    monkeypatch.setattr(setup, "record", lambda *_row: None)
    complained: list[str] = []
    monkeypatch.setattr(setup.log, "complain", lambda key, *_a, **_k: complained.append(key))
    calls: list[str] = []
    failing = {1}  # which calls fail

    def sudo(*cmd: str, what: str) -> str:
        calls.append(" ".join(cmd[1:2]))
        if len(calls) in failing:
            raise cmk_up.CmkUpError(f"{what} failed (rc=2)")
        return ""

    monkeypatch.setattr(setup, "sudo", sudo)
    setup.ensure_running()
    assert (calls, setup.started_sites) == (["start", "stop", "umount", "start"], ["v300"])
    assert complained == ["stale_tmp"]

    calls.clear()
    complained.clear()
    failing = {1, 4}  # another cause: the second start fails as well, nobody blames stunnel
    with pytest.raises(cmk_up.CmkUpError, match="rc=2"):
        setup.ensure_running()
    assert (calls, complained) == (["start", "stop", "umount", "start"], [])

    calls.clear()
    failing = {1}
    setup.started_sites = []
    monkeypatch.setattr(cmk_up.SETTINGS, "protected", {"v300"})
    with pytest.raises(cmk_up.CmkUpError, match="rc=2"):
        setup.ensure_running()
    assert (calls, setup.started_sites) == (["start"], ["v300"])


def test_a_stopped_site_offers_omd_start_and_refuses_deploy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop button turns into omd start while the site is down; deploy says why not."""

    class FakeTail:
        def __init__(self, *_args: object) -> None:
            pass

        def alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    monkeypatch.setattr(cmk_up, "Tail", FakeTail)
    monkeypatch.setattr(cmk_up, "_execute", lambda *_a, **_k: (0, []))
    monkeypatch.setattr(cmk_up, "deploy_checkout", lambda _version, _where=None: (tmp_path, ""))
    opts = cmk_up.parse_args([str(EXAMPLES / "01-minimal.yaml"), "--no-alert"])
    opts.playbook = Path(opts.playbook)

    async def scenario() -> list[object]:
        app = cmk_up.CmkUpApp(opts)
        ran: list[str] = []
        monkeypatch.setattr(app, "run_worker", lambda _work, **kw: ran.append(kw["name"]))
        notes: list[str] = []
        monkeypatch.setattr(app, "notify", lambda text, **_kw: notes.append(text))
        async with app.run_test(size=(180, 50)) as pilot:
            await pilot.pause()
            app._cu_site_up("v300", "3.0.0p1.pro", "http://localhost/v300/", None, ["sudo", "-n"])
            await pilot.pause()
            button = app.query_one("#btn-v300-stop", Button)
            seen: list[object] = [str(button.label)]
            app._cu_site_down("v300")
            seen += [str(button.label), "omd start v300" in str(button.tooltip)]
            app._cu_site_action("v300", "deploy")
            seen.append(notes[-1])
            app._cu_site_action("v300", "stop")
            seen.append(ran[-1])
            app._cu_site_done("v300", "start", ok=False)
            seen += [str(button.label), app._cu_sites["v300"].tail is None]
            app._cu_site_done("v300", "start")
            seen.append(str(button.label))
        return seen

    assert asyncio.run(scenario()) == [
        "omd stop",
        "omd start",
        True,
        "v300 is down - omd start first",
        "v300 start",
        "omd start",  # a failed start leaves it down
        True,
        "omd stop",
    ]


class FakeShell:
    """A site's files and the domain answer, as SudoWriter would see them."""

    def __init__(self, files: dict[str, str], domains: dict[str, str | None]) -> None:
        """`files` by site path, `domains` as the site's registry would answer."""
        self.files, self.domains, self.asked = files, domains, 0

    def read(self, path: str) -> str | None:
        return self.files.get(path)

    def add(self, path: str, content: bytes, **_kw: object) -> None:
        self.files[path] = content.decode()

    def flush(self) -> None:
        pass

    def run(self, command: str, **_kw: object) -> str:
        self.asked += "python3" in command
        names = shlex.split(command)[3:] if "python3" in command else []
        return "noise\n" + json.dumps({name: self.domains.get(name) for name in names})


def _settings_runner(
    settings: dict[str, Any], shell: FakeShell, mode: str = "skip"
) -> tuple[cmk_up.SiteRunner, list[tuple[str, str, str]], cmk_up.Setup]:
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec = cast(
        "cmk_up.SiteSpec",
        SimpleNamespace(
            name="v300",
            global_settings=settings,
            on_conflict=mode,
            url="http://localhost/v300/check_mk/api/1.0",
        ),
    )
    runner.opts = argparse.Namespace(dry_run=False)
    runner.shell = cast("cmk_up.SudoWriter", shell)
    runner.setting_domains, runner.version, runner.log = {}, "3.0.0p1", cmk_up.Log(verbose=False)
    rows: list[tuple[str, str, str]] = []

    def record(_kind: str, key: str, action: str, note: str = "", **_page: str) -> str:
        rows.append((key, action, note))
        return ""

    runner.record = record  # type: ignore[assignment]
    setup = object.__new__(cmk_up.Setup)
    setup.created_sites, setup.settings = [], {}
    runner.setup = setup
    runner.api = cast(
        "cmk_up.Api",
        SimpleNamespace(
            request_url=lambda *_a: SimpleNamespace(
                # astrein: disable=http-status-literal
                status_code=200,
                json=lambda: {"origin": "global"},
            )
        ),
    )
    return runner, rows, setup


def test_global_settings_go_to_their_domains_file() -> None:
    """Core to conf.d, GUI to multisite.d, mappings merged; unknown and other domains refused."""
    shell = FakeShell(
        {cmk_up.GUI_GLOBAL_MK: "user_icons_and_actions = {'old': {'icon': 'x'}}\n"},
        {"debug_log": "check_mk", "user_icons_and_actions": "multisite", "ec_x": "ec"},
    )
    icons = {"wiki": {"icon": "notes", "url": ("https://w/$HOSTNAME$", "_blank")}}
    runner, rows, setup = _settings_runner(
        {"debug_log": True, "user_icons_and_actions": icons}, shell
    )
    runner.apply_global_settings()
    core = cmk_up.parse_mk(shell.files[cmk_up.GLOBAL_MK], "core")
    gui = cmk_up.parse_mk(shell.files[cmk_up.GUI_GLOBAL_MK], "gui")
    assert core == {"debug_log": True}
    assert gui["user_icons_and_actions"] == {"old": {"icon": "x"}, **icons}
    assert rows == [
        ("debug_log", "created", ""),
        ("user_icons_and_actions", "updated", "added wiki"),
    ]
    assert setup.settings == {
        ("v300", cmk_up.GLOBAL_MK, "debug_log"): cmk_up.MISSING,
        ("v300", cmk_up.GUI_GLOBAL_MK, "user_icons_and_actions"): {"old": {"icon": "x"}},
    }
    assert shell.asked == 1
    runner.apply_global_settings()  # asked once per runner; now already there
    assert shell.asked == 1 and rows[-1][1:] == ("skipped", "already correct")

    for settings, message in (
        ({"nope": 1}, r"knows no global setting nope"),
        ({"ec_x": 1}, r"core and GUI settings only, not ec_x \(ec\)"),
    ):
        runner, _rows, _setup = _settings_runner(settings, shell)
        with pytest.raises(cmk_up.PlaybookError, match=message):
            runner.apply_global_settings()


@pytest.mark.parametrize(
    ("preset", "privileged", "settings", "expected"),
    [
        pytest.param("development", True, {}, True, id="development"),
        pytest.param("vanilla", True, {}, False, id="vanilla"),
        pytest.param("development", False, {}, False, id="no-privileged"),
        pytest.param(
            "development", True, {cmk_up.LOGIN_VIA_GET: False}, False, id="playbook-decides"
        ),
    ],
)
def test_only_a_development_site_gets_login_via_get(
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    privileged: bool,
    settings: dict[str, object],
    expected: bool,
) -> None:
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", privileged)
    runner, _rows, _setup = _settings_runner(settings, FakeShell({}, {}))
    runner.spec.preset = preset
    assert runner.gets_login_via_get is expected


@pytest.mark.parametrize(
    ("gui_mk", "expected_mk", "row"),
    [
        pytest.param(
            "other = 1\n",
            {"other": 1, cmk_up.LOGIN_VIA_GET: True},
            (cmk_up.LOGIN_VIA_GET, "set", "for the login links"),
            id="missing",
        ),
        pytest.param(
            f"{cmk_up.LOGIN_VIA_GET} = False\n",
            {cmk_up.LOGIN_VIA_GET: False},
            (cmk_up.LOGIN_VIA_GET, "kept", "already False"),
            id="already-there",
        ),
    ],
)
def test_login_via_get_is_written_only_where_missing(
    monkeypatch: pytest.MonkeyPatch,
    gui_mk: str,
    expected_mk: dict[str, object],
    row: tuple[str, str, str],
) -> None:
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    shell = FakeShell({cmk_up.GUI_GLOBAL_MK: gui_mk}, {})
    runner, rows, _setup = _settings_runner({}, shell)
    runner.spec.preset = "development"
    runner.enable_login_via_get()
    assert cmk_up.parse_mk(shell.files[cmk_up.GUI_GLOBAL_MK], "gui") == expected_mk
    assert rows == [row]


def test_a_playbook_value_overwrites_login_via_get_left_by_an_earlier_run() -> None:
    """Even with on_conflict fail: the True is cmk-up's own, not the site's."""
    shell = FakeShell(
        {cmk_up.GUI_GLOBAL_MK: f"{cmk_up.LOGIN_VIA_GET} = True\n"},
        {cmk_up.LOGIN_VIA_GET: "multisite"},
    )
    runner, _rows, _setup = _settings_runner({cmk_up.LOGIN_VIA_GET: False}, shell, mode="fail")
    runner.apply_global_settings()
    gui = cmk_up.parse_mk(shell.files[cmk_up.GUI_GLOBAL_MK], "gui")
    assert gui == {cmk_up.LOGIN_VIA_GET: False}


def test_the_revert_puts_global_settings_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """An earlier value comes back, one that was not set goes; other settings stay."""
    shell = FakeShell(
        {cmk_up.GUI_GLOBAL_MK: "a = 2\nb = 3\nkeep = 1\n", cmk_up.GLOBAL_MK: "c = 1\n"}, {}
    )
    monkeypatch.setattr(cmk_up, "SudoWriter", lambda *_a, **_k: shell)
    setup = object.__new__(cmk_up.Setup)
    setup.opts, setup.log = argparse.Namespace(dry_run=False), cmk_up.Log(verbose=False)
    rows: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        setup, "record", lambda _s, _k, key, action, note="": rows.append((key, action, note))
    )
    setup.settings = {
        ("v300", cmk_up.GUI_GLOBAL_MK, "a"): 1,
        ("v300", cmk_up.GUI_GLOBAL_MK, "b"): cmk_up.MISSING,
        ("v300", cmk_up.GLOBAL_MK, "c"): cmk_up.MISSING,
    }
    setup._undo_settings()
    assert cmk_up.parse_mk(shell.files[cmk_up.GUI_GLOBAL_MK], "gui") == {"a": 1, "keep": 1}
    assert cmk_up.parse_mk(shell.files[cmk_up.GLOBAL_MK], "core") == {}
    assert [action for _key, action, _note in rows] == ["removed"] * 3


def test_value_raw_per_setting_and_per_entry(tmp_path: Path) -> None:
    """Tuples and True through value_raw, for a whole setting or one entry of a mapping."""
    path = _playbook(
        tmp_path / "a.yaml",
        "sites:\n  v300:\n    global_settings:\n"
        "      wato_hide_varnames: {value_raw: 'False'}\n"
        "      user_icons_and_actions:\n"
        "        plain: {icon: backup}\n"
        "        wiki: {value_raw: \"{'icon': 'notes', 'url': ('u', '_blank')}\"}\n",
    )
    spec = cmk_up.load_playbook(path, {}).phases[0].specs[0]
    assert spec.global_settings == {
        "wato_hide_varnames": False,
        "user_icons_and_actions": {
            "plain": {"icon": "backup"},
            "wiki": {"icon": "notes", "url": ("u", "_blank")},
        },
    }


def test_verify_only_asks_for_the_domains_and_checks_core_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--verify-only never wrote, so it asks the site; GUI settings are not compared."""
    monkeypatch.setattr(cmk_up.SETTINGS, "privileged", True)
    shell = FakeShell({}, {"use_dns_cache": "check_mk", "user_icons_and_actions": "multisite"})
    runner, _rows, _setup = _settings_runner(
        {"use_dns_cache": False, "user_icons_and_actions": {"wiki": {"icon": "notes"}}}, shell
    )
    asked: list[str] = []

    def get(_method: str, url: str, _what: str) -> SimpleNamespace:
        asked.append(url.rsplit("/", 1)[-1])
        # astrein: disable=http-status-literal
        return SimpleNamespace(status_code=200, json=lambda: {"value": False})

    runner.api = cast("cmk_up.Api", SimpleNamespace(request_url=get))
    monkeypatch.setattr(runner, "_tally", lambda *_a: None)
    assert runner.verify_global_settings() == []
    assert (shell.asked, asked) == (1, ["use_dns_cache"])


def _fake_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, files: dict[str, str]
) -> list[str]:
    """http(s) answered from `files` (url -> text), the mirror in tmp_path; the urls asked."""
    monkeypatch.setattr(cmk_up, "REMOTE_ROOT", tmp_path / "mirror")
    monkeypatch.setattr(cmk_up, "FETCHED", {})
    monkeypatch.setattr(cmk_up, "PLAYBOOK_FILES", set())
    asked: list[str] = []

    def get(url: str, **_kw: object) -> SimpleNamespace:
        asked.append(url)
        text = files.get(url)
        return SimpleNamespace(
            status_code=404 if text is None else 200, content=(text or "").encode()
        )

    monkeypatch.setattr("cmk_up.cli.requests.get", get)
    return asked


def test_a_playbook_from_a_url_brings_its_relative_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Includes and imports next to a remote playbook come from the same server, once each;
    nothing remote is watched, and labels name the URL."""
    base = "https://srv/books"
    asked = _fake_server(
        monkeypatch,
        tmp_path,
        {
            f"{base}/main.yaml": "include: [../common/defaults.yaml]\n"
            "imports: {h: ./h.py}\nsites:\n  v300:\n    hosts: 'h.hosts()'\n",
            "https://srv/common/defaults.yaml": "defaults: {seed: 7}\n",
            f"{base}/h.py": "def hosts():\n    return {'web': {}}\n",
        },
    )
    path = cmk_up.resolve_playbook(f"{base}/main.yaml")
    spec = cmk_up.load_playbook(path, {}).phases[0].specs[0]
    assert ([host.name for host in spec.hosts], spec.seed) == (["web"], 7)
    assert sorted(asked) == sorted(
        [f"{base}/main.yaml", "https://srv/common/defaults.yaml", f"{base}/h.py"]
    )
    assert not cmk_up.PLAYBOOK_FILES
    assert cmk_up._playbook_label(path) == f"{base}/main.yaml"

    local = _playbook(tmp_path / "local.yaml", f"include: [{base}/../common/defaults.yaml]\n")
    cmk_up.merged_playbooks([local])  # an include given as a URL
    with pytest.raises(cmk_up.PlaybookError, match=r"cannot fetch https://srv/nope.yaml: HTTP 404"):
        cmk_up.resolve_playbook("https://srv/nope.yaml")


def test_a_playbook_url_with_a_query_is_fetched_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The query stays on the one GET; reading the copy asks the server nothing more."""
    url = "https://srv/x.yaml?ref=b"
    asked = _fake_server(monkeypatch, tmp_path, {url: "sites: {v300: {}}\n"})
    cmk_up.load_playbook(cmk_up.resolve_playbook(url), {})
    assert asked == [url]


def test_sftp_goes_through_scp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """User, port and a home-relative path as scp wants them; its complaint is the error."""
    monkeypatch.setattr(cmk_up, "REMOTE_ROOT", tmp_path / "mirror")
    monkeypatch.setattr(cmk_up, "FETCHED", {})
    calls: list[list[str]] = []

    def run(argv: list[str], **_kw: object) -> SimpleNamespace:
        calls.append(argv)
        Path(argv[-1]).write_text("sites: {v300: {}}\n")
        return SimpleNamespace(returncode=0 if len(calls) == 1 else 1, stderr="Permission denied")

    monkeypatch.setattr("cmk_up.cli.subprocess.run", run)
    path = cmk_up.resolve_playbook("sftp://me@box:2222/~/books/x.yaml")
    assert calls[0][:-1] == ["scp", "-q", "-P", "2222", "me@box:books/x.yaml"]
    assert path == tmp_path / "mirror/sftp/me@box:2222/~/books/x.yaml"
    with pytest.raises(cmk_up.PlaybookError, match=r"sftp://box/abs/y\.yaml: Permission denied"):
        cmk_up.resolve_playbook("sftp://box/abs/y.yaml")
    assert calls[1][2] == "box:/abs/y.yaml"


def test_dpkg_busy_reads_the_lock_holders(tmp_path: Path) -> None:
    """Who holds a dpkg lock per /proc/locks, by inode (btrfs: the device differs); a waiter,
    another file or a name alone is not."""
    lock, other = tmp_path / "lock-frontend", tmp_path / "other"
    lock.touch()
    other.touch()
    inode, elsewhere = lock.stat().st_ino, other.stat().st_ino
    (tmp_path / "locks").write_text(
        f"1: POSIX  ADVISORY  WRITE 42 00:2f:{inode} 0 EOF\n"
        f"1: -> POSIX  ADVISORY  WRITE 43 00:2f:{inode} 0 EOF\n"
        f"2: FLOCK  ADVISORY  WRITE 44 00:2f:{elsewhere} 0 EOF\n"
    )
    for pid, name in (("42", "apt"), ("44", "unattended-upgr")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "comm").write_text(f"{name}\n")
    assert cmk_up.dpkg_busy(tmp_path / "locks", [lock, tmp_path / "missing"], tmp_path) == [
        "42 (apt)"
    ]
    assert cmk_up.dpkg_busy(tmp_path / "nope", [lock], tmp_path) == []


def test_a_held_dpkg_lock_is_waited_for_and_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """Busy before: wait first. Taken meanwhile: wait, try once more. Nobody: fail as is."""
    setup = object.__new__(cmk_up.Setup)
    setup.log = cmk_up.Log(verbose=False)
    monkeypatch.setattr("cmk_up.cli.time.sleep", lambda _s: None)
    answers: list[list[str]] = []
    monkeypatch.setattr(cmk_up, "dpkg_busy", lambda: answers.pop(0) if answers else [])
    tries: list[int] = []

    def run() -> str:
        tries.append(1)
        if len(tries) == 1:
            answers.extend([["5 (apt)"], ["5 (apt)"], []])  # apt took the lock meanwhile
            raise cmk_up.CmkUpError("installing failed (rc=1)")
        return "3.0.0p1.pro"

    answers.extend([["4 (unattended-upgr)"], []])  # busy at the start, then free
    assert setup.dpkg_retried(run) == "3.0.0p1.pro"
    assert (len(tries), answers) == (2, [])

    def broken() -> str:
        raise cmk_up.CmkUpError("broken package (rc=100)")

    with pytest.raises(cmk_up.CmkUpError, match="rc=100"):
        setup.dpkg_retried(broken)

    monkeypatch.setattr(cmk_up, "DPKG_WAIT", 0)
    monkeypatch.setattr(cmk_up, "dpkg_busy", lambda: ["5 (apt)"])
    with pytest.raises(cmk_up.SiteError, match=r"still busy after 0 minutes: 5 \(apt\)"):
        setup.dpkg_retried(broken)


def _git(where: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=where,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, clash: bool) -> tuple[Path, str]:
    """A checkout one commit of its own ahead of origin/master, origin one further (the
    site's build, its commit in OMD_VERSIONS); `clash`: both change the same line."""
    for var, value in (
        ("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig")),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_AUTHOR_NAME", "a"),
        ("GIT_AUTHOR_EMAIL", "a@b"),
        ("GIT_COMMITTER_NAME", "a"),
        ("GIT_COMMITTER_EMAIL", "a@b"),
    ):
        monkeypatch.setenv(var, value)
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"

    def commit(where: Path, name: str, text: str) -> None:
        (where / name).write_text(text)
        _git(where, "add", name)
        _git(where, "commit", "-qm", f"{name}: {text}")

    origin.mkdir()
    _git(origin, "init", "-qb", "master")
    commit(origin, "a", "1\n")
    _git(tmp_path, "clone", "-q", str(origin), str(checkout))
    commit(origin, "a" if clash else "b", "site\n")
    commit(checkout, "a", "mine\n")
    (tmp_path / "versions" / "3.0.0p1.pro" / "share" / "doc").mkdir(parents=True)
    (tmp_path / "versions" / "3.0.0p1.pro" / cmk_up.REBASE_COMMIT).write_text(
        _git(origin, "rev-parse", "HEAD") + "\n"
    )
    monkeypatch.setattr(cmk_up, "OMD_VERSIONS", tmp_path / "versions")
    return checkout, _git(origin, "rev-parse", "HEAD")


def _rebase(
    monkeypatch: pytest.MonkeyPatch,
    checkout: Path,
    presses: list[str],
    watcher: object = None,
    busy: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Press rebase in v300's window, then `presses` as each button shows up; the site log's
    lines and the notifications; `busy` gets what the spinner line said meanwhile."""
    said: list[str] = []
    notified: list[str] = []

    async def scenario() -> None:
        app = _app(monkeypatch)
        monkeypatch.setattr(app, "_cu_sink", lambda _site: lambda _kind, line: said.append(line))
        monkeypatch.setattr(app, "notify", lambda text, **_k: notified.append(text))
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            app._cu_sites["v300"] = cmk_up._SiteWindow(
                "v300", "3.0.0p1.pro", [], checkout, watcher=cast("cmk_up.Watcher", watcher)
            )
            app.site_action("v300", "rebase")
            for key in presses:
                for _ in range(400):
                    await pilot.pause(0.05)
                    if busy is not None:
                        busy.append(str(app.screen.query_one("#rebase-busy", Label).content))
                    if found := app.screen.query(f"#rebase-{key}"):
                        found.first(Button).press()  # a click looks the button up anew: racy
                        break
            await pilot.pause(0.2)

    asyncio.run(scenario())
    return said, notified


def test_rebase_onto_the_sites_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """go ahead puts the checkout's own commit onto the site's; a second press is there."""
    checkout, base = _repos(tmp_path, monkeypatch, clash=False)
    assert _rebase(monkeypatch, checkout, ["go", "ok"]) == (
        [f"rebase: rebased onto {base[:11]}"],
        [],
    )
    parent = _git(checkout, "log", "-2", "--format=%H %s").splitlines()
    assert parent == [parent[0], f"{base} b: site"]
    assert parent[0].endswith("a: mine")
    assert _rebase(monkeypatch, checkout, ["ok"])[0] == [
        f"rebase: already there: the checkout starts at {base[:11]}"
    ]


def test_a_second_rebase_replays_only_the_checkouts_own_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upstream fork point is stale after the first rebase (fetching a sha moves no
    origin branch); starting there would replay the first build's commits onto the next."""
    checkout, _ = _repos(tmp_path, monkeypatch, clash=False)
    _rebase(monkeypatch, checkout, ["go", "ok"])
    origin = tmp_path / "origin"
    (origin / "b").write_text("later\n")
    _git(origin, "commit", "-qam", "b: later")
    later = _git(origin, "rev-parse", "HEAD")
    (tmp_path / "versions" / "3.0.0p1.pro" / cmk_up.REBASE_COMMIT).write_text(later + "\n")
    assert _rebase(monkeypatch, checkout, ["go", "ok"])[0] == [f"rebase: rebased onto {later[:11]}"]
    assert _git(checkout, "log", "-3", "--format=%s").splitlines() == [
        "a: mine",
        "b: later",
        "b: site",
    ]


def test_a_rebase_with_a_conflict_is_predicted_and_can_be_aborted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run warns (abort focused), the rebase stops, abort rebase puts it back; keep
    leaves it stopped, and then the next try refuses."""
    checkout, _ = _repos(tmp_path, monkeypatch, clash=True)
    head = (checkout / ".git" / "refs" / "heads" / "master").read_text()
    said, _ = _rebase(monkeypatch, checkout, ["go", "abort_rebase", "ok"])
    assert said == ["rebase: rebase aborted, the checkout is as it was"]
    assert (checkout / ".git" / "refs" / "heads" / "master").read_text() == head
    assert not (checkout / ".git" / "rebase-merge").exists()
    said, _ = _rebase(monkeypatch, checkout, ["go", "keep"])
    assert said == [f"rebase: stopped on a conflict, left for you in {cmk_up.tilde(checkout)}"]
    said, _ = _rebase(monkeypatch, checkout, ["ok"])
    assert said == ["rebase: something waits to be finished first: .git/rebase-merge"]


def test_no_rebase_while_cmk_dev_deploy_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would deploy a half-rebased tree."""
    watcher = SimpleNamespace(alive=lambda: True, stop=lambda: None)
    assert _rebase(monkeypatch, tmp_path, [], watcher) == ([], ["v300: stop deploy first"])


def test_the_rebase_tooltip_shows_its_commands(tmp_path: Path) -> None:
    """Built from rebase_argvs, like every other site window help."""
    text = cmk_up.site_action_help("v300", "rebase", [], tmp_path)
    assert "git fetch origin '$BASE'" in text
    assert f"/{cmk_up.REBASE_COMMIT})" in text
    assert "git rebase --onto '$BASE' '$(git merge-base HEAD @{upstream})'" in text


def test_a_spinner_says_which_git_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow fetch: the spinner line names it while it runs, and is empty once it is through."""
    checkout, _ = _repos(tmp_path, monkeypatch, clash=False)
    argvs = cmk_up.rebase_argvs
    monkeypatch.setattr(cmk_up, "rebase_argvs", lambda *a: {**argvs(*a), "fetch": ["sleep", "1"]})
    busy: list[str] = []
    _rebase(monkeypatch, checkout, ["ok"], busy=busy)  # git show finds nothing unfetched
    assert any(
        line[:1] in trickkiste_widgets.SPINNER and line.endswith(" sleep 1 …") for line in busy
    )
    assert busy[-1] == ""


@pytest.mark.parametrize(
    "page",
    [
        '<meta name="cmk-csrf-token" content="t0k3n">',  # 3.0
        '<script>var global_csrf_token = "t0k3n";</script>',  # 2.5
    ],
)
def test_the_trial_gate_finds_the_csrf_token_of_2_5_and_3_0(page: str) -> None:
    """2.5 has no meta tag: the gate stayed undecided there (2026-11-27)."""
    token = cmk_up.CSRF_TOKEN.search(page)
    assert token and (token[1] or token[2]) == "t0k3n"


def test_recent_playbooks_are_newest_first_without_examples_or_stdin(tmp_path: Path) -> None:
    """The start dialog's history: deduplicated, gone files dropped, URLs kept."""
    one, two = tmp_path / "one.yaml", tmp_path / "two.yaml"
    one.write_text("{}")
    two.write_text("{}")
    example = next(iter(cmk_up.example_playbooks().values()))
    cmk_up.remember_playbooks([str(one), "-"], [one, cmk_up.STDIN])
    cmk_up.remember_playbooks(["https://x/p.yaml", "ex"], [tmp_path / "mirror.yaml", example])
    cmk_up.remember_playbooks([str(two), str(one)], [two, one])
    two.unlink()
    assert cmk_up.recent_playbooks() == [str(one), "https://x/p.yaml"]


def test_the_start_dialog_answers_with_more_command_line(tmp_path: Path) -> None:
    """Ticked playbooks in the order ticked, a browsed one too, then rm and deploy."""
    (tmp_path / "browsed.yaml").write_text("{}")
    examples = cmk_up.example_playbooks()
    first, second = list(examples.values())[:2]

    async def scenario() -> list[str] | None:
        app = cmk_up.StartApp(["/gone/recent.yaml"], examples, tmp_path)
        async with app.run_test(size=(140, 40)) as pilot:
            picks = app.query_one("#start-picks", SelectionList)
            picks.select(str(second))
            picks.select(str(first))
            app.query_one("#start-tree", DirectoryTree).post_message(
                DirectoryTree.FileSelected(
                    app.query_one("#start-tree", DirectoryTree).root,
                    tmp_path / "browsed.yaml",
                )
            )
            await pilot.pause()
            app.query_one("#start-rm", RadioSet).query(RadioButton)[1].value = True
            app.query_one("#start-deploy", Checkbox).value = True
            await pilot.click("#start-run")
        return app.return_value

    assert asyncio.run(scenario()) == [
        str(second),
        str(first),
        str((tmp_path / "browsed.yaml").resolve()),
        "--rm=sites",
        "--deploy=watch",
    ]


def test_the_start_dialog_wants_a_playbook_or_a_removal(tmp_path: Path) -> None:
    """run with nothing ticked stays in the dialog."""

    async def scenario() -> bool:
        app = cmk_up.StartApp([], {}, tmp_path)
        async with app.run_test(size=(140, 40)) as pilot:
            app.query_one("#start-deploy", Checkbox).value = True
            await pilot.click("#start-run")
            return app.is_running

    assert asyncio.run(scenario())
