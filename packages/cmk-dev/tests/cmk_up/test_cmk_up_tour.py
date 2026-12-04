#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""cmk-up's `tour:` steps against a fake page, and the runtime state UI tickets need."""

# ruff: noqa: SLF001

import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cmk_up import cli as cmk_up


class FakeLocator:
    """Records what a step does to it; a description in `page.missing` is not on the page."""

    def __init__(self, page: "FakePage", desc: str) -> None:
        """`desc` says how it was found."""
        self.page, self.desc = page, desc

    @property
    def first(self) -> "FakeLocator":
        return self

    def _there(self) -> bool:
        return not any(gone in self.desc for gone in self.page.missing)

    def _do(self, what: str) -> None:
        if not self._there():
            raise TimeoutError(f"{self.desc} is not there")
        self.page.calls.append(f"{what} {self.desc}")

    def filter(self, has: "FakeLocator | None" = None, **_kwargs: object) -> "FakeLocator":
        return self if has is None else FakeLocator(self.page, f"{self.desc}:has({has.desc})")

    def locator(self, selector: str) -> "FakeLocator":
        return FakeLocator(self.page, f"{self.desc} >> {selector}")

    def count(self) -> int:
        return int(self._there())

    def scroll_into_view_if_needed(self) -> None:
        pass

    def bounding_box(self) -> dict[str, float] | None:
        return {"x": 10, "y": 10, "width": 20, "height": 10} if self._there() else None

    def hover(self) -> None:
        self._do("hover")

    def click(self) -> None:
        self._do("click")
        if "_login" in self.desc:
            self.page.url = "index.py"

    def fill(self, text: str) -> None:
        self._do(f"fill{text!r}")

    def press_sequentially(self, text: str, delay: float) -> None:  # noqa: ARG002
        self._do(f"type {text!r} into")

    def wait_for(self, state: str, timeout: float) -> None:
        self._do(f"wait {state} {timeout:.0f} for")

    def screenshot(self, path: str) -> None:
        self._do(f"shot {Path(path).name} of")

    def evaluate(self, _js: str, arg: list[object]) -> list[float]:
        self._do(f"scroll {arg[0]}")
        if arg[0] == "page":
            self.page.missing.discard("edge-7")  # the virtual table renders it on page two
        return [100.0 * len(self.page.calls), 500.0]


class FakePage:
    def __init__(self) -> None:
        """Nothing done yet, everything there."""
        self.calls: list[str] = []
        self.missing: set[str] = set()
        self.url = ""
        self.keyboard = SimpleNamespace(
            down=lambda key: self.calls.append(f"down {key}"),
            up=lambda key: self.calls.append(f"up {key}"),
        )

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    def get_by_text(self, text: str, *, exact: bool = False) -> FakeLocator:
        return FakeLocator(self, f"text={text}{'!' if exact else ''}")

    def get_by_role(self, role: str, name: str | None = None) -> FakeLocator:
        return FakeLocator(self, f"role={role}:{name}")

    def goto(self, url: str) -> None:
        self.url = url
        self.calls.append(f"goto {url.rsplit('/', 1)[-1]}")

    def evaluate(self, js: str, _arg: object = None) -> int:
        if js == cmk_up._CAPTION_JS:
            self.calls.append(f"caption {_arg}")
        return 0

    def screenshot(self, path: str) -> None:
        self.calls.append(f"shot {Path(path).name}")


def _playbook(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "tour.yaml"
    path.write_text(text)
    return path


TOUR_SITE = """
sites:
  v300:
    users: {operator: {password: pw-operator-1234, roles: [user]}}
"""


def _tour(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    steps: str,
    missing: frozenset[str] = frozenset(),
) -> tuple[FakePage, list[cmk_up.Row]]:
    """`steps` (a YAML list) run against a fake page on a logged-in v300."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", "hybrid")
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_speed", 10_000.0)  # no waiting
    path = _playbook(tmp_path, f"{TOUR_SITE}tour: {steps}\n")
    phase = cmk_up.load_playbook(path, {}).phases[0]
    log = cmk_up.Log(verbose=False)
    page = FakePage()
    page.missing = set(missing)
    tab = cmk_up.DemoTab(cast("Any", page), "http://localhost/v300/check_mk/", log)
    tab.user = "cmkadmin"
    monkeypatch.setattr(log.browser, "tab", lambda _spec, _edition: tab)
    log.browser.tabs["v300"] = tab
    paused: list[str] = []
    monkeypatch.setattr(cmk_up, "pause", lambda stage, *_a: paused.append(stage))
    opts = argparse.Namespace(playbook=path, dry_run=False, pause=True, verify_only=False)
    setup = cast(
        "cmk_up.Setup",
        SimpleNamespace(opts=opts, log=log, runners={"v300": SimpleNamespace(edition="pro")}),
    )
    rows: list[cmk_up.Row] = []
    cmk_up.run_tour(phase, setup, rows)
    page.calls += [f"pause {stage}" for stage in paused]
    return page, rows


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (
            "[{open: monitor_all_hosts.py, as: operator}]",
            [
                "goto logout.py",
                "goto login.py",
                "click input[name='_username']",
                "fill'' input[name='_username']",
                "type 'operator' into input[name='_username']",
                "click input[name='_password']",
                "fill'' input[name='_password']",
                "type 'pw-operator-1234' into input[name='_password']",
                "click input[name='_login']",
                "goto monitor_all_hosts.py",
                # back to the REST user once the tour is over
                "goto logout.py",
                "goto login.py",
                "click input[name='_username']",
                "fill'' input[name='_username']",
                "type 'cmkadmin' into input[name='_username']",
                "click input[name='_password']",
                "fill'' input[name='_password']",
                "type 'cmk' into input[name='_password']",
                "click input[name='_login']",
            ],
        ),
        ("[{caption: only the octet is bold}]", ["caption only the octet is bold"]),
        (
            "[{hover: {row: edge-7, column: name}, hold: 2}]",
            ["hover tr:has(text=edge-7!) >> td[data-column-id='name']"],
        ),
        ("[{click: {role: button, name: More}}]", ["click role=button:More"]),
        (
            "[{type: edge-10, into: search}]",
            ["click input[type='search']", "fill'' input", "type 'edge-10' into input"],
        ),
        ("[{key: [Alt, k], hold: 3}]", ["down Alt", "down k", "up k", "up Alt"]),
        ("[{scroll: table, to: bottom, speed: 0.5}]", ["scroll bottom .monitoring-table"]),
        ("[{wait: {text: Run service discovery}}]", ["wait visible 10000 for text=Run"]),
        ("[{shot: slide-in.png, of: .slide-in}]", ["shot slide-in.png of .slide-in"]),
        ("[{shot: page.png}]", ["shot page.png"]),
        ("[{pause: now try it yourself}]", ["pause tour: now try it yourself"]),
    ],
)
def test_each_step_kind_does_its_thing_on_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, steps: str, expected: list[str]
) -> None:
    """One row per step, done; what it did to the page in order (prefixes)."""
    page, rows = _tour(tmp_path, monkeypatch, steps)
    assert [(row.kind, row.action) for row in rows] == [("tour", "done")]
    calls = [call for call in page.calls if not call.startswith("caption ")] or page.calls
    assert len(calls) == len(expected), calls
    assert all(call.startswith(want) for call, want in zip(calls, expected, strict=True)), calls


def test_scroll_to_a_row_pages_down_until_the_table_renders_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new tables are virtual: the row shows up only once scrolled near."""
    page, rows = _tour(
        tmp_path, monkeypatch, "[{scroll: table, to: edge-7}]", frozenset({"edge-7"})
    )
    assert rows[0].action == "done"
    assert page.calls[0].startswith("scroll page")


def test_a_row_to_click_is_paged_down_to_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """hover and click on a {row} find it the way scroll does."""
    page, rows = _tour(
        tmp_path, monkeypatch, "[{click: {row: edge-7, column: name}}]", frozenset({"edge-7"})
    )
    assert rows[0].action == "done"
    assert [call.split(" >> ")[0] for call in page.calls] == [
        "scroll page .monitoring-table, table.data",
        "click tr:has(text=edge-7!)",
    ]


def test_a_row_that_never_renders_is_paged_down_to_only_so_far(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A table that keeps loading rows as it scrolls has no end to stop at."""
    pages = 3
    monkeypatch.setattr(cmk_up, "TOUR_ROW_PAGES", pages)
    page, rows = _tour(
        tmp_path, monkeypatch, "[{hover: {row: ghost, column: name}}]", frozenset({"ghost"})
    )
    assert rows[0].action == "failed"
    assert "no row ghost, column name down to the end" in rows[0].note
    assert sum(call.startswith("scroll page") for call in page.calls) == pages


def test_a_missing_target_is_a_failed_row_with_a_screenshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a crash: the next step runs anyway."""
    page, rows = _tour(
        tmp_path,
        monkeypatch,
        "[{click: {text: Nope}}, {caption: next}]",
        frozenset({"Nope"}),
    )
    assert [row.action for row in rows] == ["failed", "done"]
    assert "tour-main-1-failed.png" in rows[0].note
    assert "shot tour-main-1-failed.png" in page.calls


def test_dry_run_and_demo_off_say_the_steps_instead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No browser in a dry run, no tour with --demo=off: a line per step, a line for all."""
    path = _playbook(tmp_path, f"{TOUR_SITE}tour: [{{open: view.py}}, {{key: Escape}}]\n")
    phase = cmk_up.load_playbook(path, {}).phases[0]
    said: list[str] = []
    log = SimpleNamespace(
        dry=said.append, warning=said.append, head=lambda _text: None, browser=None
    )
    opts = argparse.Namespace(playbook=path, dry_run=True)
    setup = cast("cmk_up.Setup", SimpleNamespace(opts=opts, log=log, runners={}))
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", "hybrid")
    cmk_up.run_tour(phase, setup, [])
    monkeypatch.setattr(cmk_up.SETTINGS, "demo", None)
    cmk_up.run_tour(phase, setup, [])
    assert said == [
        "tour 1. open view.py",
        "tour 2. key Escape",
        "phase 'main': 2 tour step(s) skipped (--demo=off)",
    ]


@pytest.mark.parametrize(
    ("tour", "error"),
    [
        ("[{open: v.py, as: nobody}]", "user 'nobody' has no password on site 'v300'"),
        ("[{open: v.py, site: v999}]", "no site 'v999' in the phase"),
        ("[{hover: {row: a, col: b}}]", "a target is a CSS selector"),
        ("[{scroll: table, speed: 0}]", "speed is a number > 0"),
    ],
)
def test_a_tour_is_checked_when_the_playbook_loads(tmp_path: Path, tour: str, error: str) -> None:
    """Before anything runs: users, sites, targets, numbers."""
    path = _playbook(tmp_path, f"{TOUR_SITE}tour: {tour}\n")
    with pytest.raises(cmk_up.PlaybookError, match=error):
        cmk_up.load_playbook(path, {})


def test_phases_take_their_own_tour(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Not a top-level one; --list-phases lists each phase's steps."""
    path = _playbook(tmp_path, "tour: [{caption: x}]\nphases: [{name: a, sites: {v300: {}}}]\n")
    with pytest.raises(cmk_up.PlaybookError, match="takes a tour: per phase"):
        cmk_up.load_playbook(path, {})
    path.write_text("phases: [{name: a, sites: {v300: {}}, tour: [{open: view.py}]}]\n")
    assert cmk_up.main([str(path), "--list-phases"]) == cmk_up.EXIT_OK
    assert capsys.readouterr().out == "a\tv300\t\n\ttour 1. open view.py\n"


@pytest.mark.parametrize(
    ("cli", "expected"), [([], "hybrid"), (["--demo=off"], "off"), (["--demo=full"], "full")]
)
def test_a_tour_implies_demo_unless_told_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: list[str], expected: str
) -> None:
    """A tour needs the browser; --demo=off skips the tour instead."""
    monkeypatch.setattr(cmk_up, "SETTINGS", cmk_up._Settings())
    path = _playbook(tmp_path, f"{TOUR_SITE}tour: [{{caption: x}}]\n")
    opts = cmk_up.parse_args([str(path), "--list-phases", *cli])
    opts.playbook = path
    opts.from_cli = {"demo"} if cli else set()
    cmk_up.prepare(opts, cmk_up.Log(verbose=False))
    assert opts.demo == expected


def test_tour_only_needs_a_tour(tmp_path: Path) -> None:
    """--tour-only without one is an error, before anything runs."""
    path = _playbook(tmp_path, "sites: {v300: {}}\n")
    opts = cmk_up.parse_args([str(path), "--list-phases", "--tour-only"])
    opts.playbook = path
    with pytest.raises(cmk_up.PlaybookError, match="no tour"):
        cmk_up.prepare(opts, cmk_up.Log(verbose=False))


# --------------------------------------------------------------- runtime state

MARKED = """
sites:
  v300:
    service_groups: {sg_web: Web services}
    time_periods: {never: Never, office: {active_time_ranges: [{day: monday}]}}
    hosts:
      db-down-1:
        acked: true
        comments: [first, second]
        services: [{name: Backup, state: CRIT, downtime: {duration: 30, comment: patch}}]
      web-01: {services: [{name: Load, state: OK}]}
"""


def _runner(tmp_path: Path, answers: dict[str, int]) -> tuple[cmk_up.SiteRunner, list[str]]:
    spec = cmk_up.load_playbook(_playbook(tmp_path, MARKED), {}).phases[0].specs[0]
    runner = object.__new__(cmk_up.SiteRunner)
    runner.spec, runner.setup, runner.edition = spec, None, "pro"
    runner.phase = cast("cmk_up.Phase", SimpleNamespace(name="main"))
    runner.log, runner.rows = cmk_up.Log(verbose=False), []
    runner.opts = argparse.Namespace(dry_run=False, verify_only=False)
    runner.demo = cast("cmk_up.Demo", SimpleNamespace(show=lambda *_a: None))
    sent: list[str] = []

    def request(
        method: str, path: str, payload: dict[str, Any] | None = None, **_kw: object
    ) -> object:
        sent.append(f"{method} {path} {payload}")
        return SimpleNamespace(
            status_code=answers.get(path, 204), json=lambda: {"title": "Host has no problem."}
        )

    runner.api = cast("cmk_up.Api", SimpleNamespace(request=request))
    return runner, sent


def test_marks_are_set_through_rest_and_a_refusal_is_a_failed_row(tmp_path: Path) -> None:
    """Checkmk refuses to acknowledge what has no problem: a failed row with its answer."""
    runner, sent = _runner(tmp_path, {"/domain-types/acknowledge/collections/host": 422})
    setattr(runner, "_wait_for_problems", lambda _marked: None)  # noqa: B010 - a fake
    setattr(runner, "mark_states", lambda _marked: {})  # noqa: B010 - a fake
    runner.apply_marks(runner.marked())
    assert [(row.kind, row.ident, row.action) for row in runner.rows] == [
        ("acknowledgement", "db-down-1", "failed"),
        ("comment", "db-down-1", "set"),
        ("comment", "db-down-1", "set"),
        ("downtime", "db-down-1/Backup", "set"),
    ]
    assert runner.rows[0].note == "HTTP 422: Host has no problem."
    assert "'service_descriptions': ['Backup']" in sent[3]
    assert "'comment': 'patch'" in sent[3]


def test_a_rerun_on_a_kept_site_sets_nothing_twice(tmp_path: Path) -> None:
    """Acknowledged, in a downtime, a comment of the same text: skipped, the rest is set."""
    runner, sent = _runner(tmp_path, {})
    states = {
        ("db-down-1", ""): {"acknowledged": 1, "comments_with_info": [[7, "cmkadmin", "first"]]},
        ("db-down-1", "Backup"): {"scheduled_downtime_depth": 1},
    }
    setattr(runner, "_wait_for_problems", lambda _marked: None)  # noqa: B010 - a fake
    setattr(runner, "mark_states", lambda _marked: states)  # noqa: B010 - a fake
    runner.apply_marks(runner.marked())
    assert [(row.kind, row.action) for row in runner.rows] == [
        ("acknowledgement", "skipped"),
        ("comment", "skipped"),
        ("comment", "set"),
        ("downtime", "skipped"),
    ]
    assert len(sent) == 1


def test_marks_are_read_back_from_livestatus(tmp_path: Path) -> None:
    """An acknowledgement brings a comment of its own: more comments than declared is fine."""
    runner, _sent = _runner(tmp_path, {})
    states = {
        ("db-down-1", ""): {"acknowledged": 1, "comments": [1, 2, 3]},
        ("db-down-1", "Backup"): {"scheduled_downtime_depth": 0, "comments": []},
    }
    setattr(runner, "mark_states", lambda _marked: states)  # noqa: B010 - a fake
    assert runner.verify_marks() == ["service db-down-1/Backup: not in a downtime"]


def test_groups_and_time_periods_are_created_and_reverted(tmp_path: Path) -> None:
    """A time period without ranges is one that is never active."""
    runner, sent = _runner(tmp_path, {})

    def ensure(otype: cmk_up.ObjectType, ident: str, body: object, _update: object) -> str:
        sent.append(f"{otype.domain} {ident} {body}")
        return "created"

    setattr(runner, "ensure", ensure)  # noqa: B010 - a fake
    runner.apply_service_groups()
    runner.apply_time_periods()
    assert sent == [
        "service_group_config sg_web {'name': 'sg_web', 'alias': 'Web services'}",
        "time_period never {'name': 'never', 'active_time_ranges': [], 'alias': 'Never'}",
        (
            "time_period office {'name': 'office', 'active_time_ranges': [{'day': 'monday'}], "
            "'alias': 'office'}"
        ),
    ]
    assert {"service group", "time period"} <= set(cmk_up.Setup._UNDO_PATHS)


def test_the_revert_lifts_marks_only_where_the_host_stays(tmp_path: Path) -> None:
    """A host the run created takes its marks along; on an existing one they are removed."""
    runner, sent = _runner(tmp_path, {})
    setup = object.__new__(cmk_up.Setup)
    setup.opts = argparse.Namespace(dry_run=False)
    setup.log, setup.rows, setup.runners = runner.log, [], {"v300": runner}
    setup.created_sites, setup.created_objects = [], [("v300", "host", "web-01")]
    setup.marks = [
        ("v300", "comment", {"host_name": "web-01", "comment": "x"}),
        ("v300", "downtime", {"host_name": "db-down-1", "service_descriptions": ["Backup"]}),
        ("v300", "acknowledgement", {"host_name": "db-down-1"}),
    ]
    setup._undo_marks()
    assert sent == [
        (
            "POST /domain-types/acknowledge/actions/delete/invoke "
            "{'acknowledge_type': 'host', 'host_name': 'db-down-1'}"
        ),
        (
            "POST /domain-types/downtime/actions/delete/invoke "
            "{'delete_type': 'params', 'host_name': 'db-down-1', 'service_descriptions': ['Backup']}"
        ),
    ]


def test_acknowledging_waits_only_briefly_for_what_the_core_lacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An existing host with other agent data has no such service: no 180 s of nothing."""
    runner, _sent = _runner(tmp_path, {})
    runner.spec.verify_timeout = 3600
    monkeypatch.setattr(cmk_up, "VERIFY_MISSING_GRACE", 0)
    monkeypatch.setattr("cmk_up.cli.time.sleep", lambda _s: None)
    setattr(runner, "force_checks", lambda _services: None)  # noqa: B010 - a fake
    runner.demo = cast("cmk_up.Demo", SimpleNamespace(caption=lambda *_a: None))
    polls: list[int] = []

    def states(_marked: object) -> dict[tuple[str, str], dict[str, object]]:
        polls.append(1)
        return {("db-down-1", ""): {"has_been_checked": len(polls) > 1}}  # Backup: missing

    setattr(runner, "mark_states", states)  # noqa: B010 - a fake
    warned: list[str] = []
    monkeypatch.setattr(runner.log, "warning", warned.append)
    host = runner.spec.hosts[0]
    acked = cmk_up.Marks(acked="known")
    runner._wait_for_problems([(host, None, host.marks), (host, host.services[0], acked)])
    assert len(polls) == 2  # noqa: PLR2004 - the host's first poll was pending
    assert warned == ["not in the core, nothing to acknowledge: db-down-1/Backup"]


@pytest.mark.parametrize(("answer", "passed"), [(0, True), (403, False)])
def test_the_login_decides_a_new_sites_trial_mode_selection(
    monkeypatch: pytest.MonkeyPatch, answer: int, *, passed: bool
) -> None:
    """3.0 dailies send an admin there before any page; every later page would redirect."""
    monkeypatch.setattr(cmk_up.SETTINGS, "demo_speed", 10_000.0)
    page = FakePage()
    asked: list[str] = []

    def evaluate(js: str, _arg: object = None) -> int:
        asked.append(js)
        return answer if js == cmk_up._TRIAL_JS else 0

    def gate() -> None:
        page.url = "trial_mode_selection.py?_origtarget=index.py"

    monkeypatch.setattr(page, "evaluate", evaluate)
    monkeypatch.setattr(
        FakeLocator, "click", lambda self: gate() if "_login" in self.desc else None
    )
    tab = cmk_up.DemoTab(
        cast("Any", page), "http://localhost/v300/check_mk/", cmk_up.Log(verbose=False)
    )
    if passed:
        tab.login("cmkadmin", "cmk")
        assert page.calls[-1] == "goto index.py"  # off the gate at once
    else:
        with pytest.raises(cmk_up.DemoError, match=r"did not take the decision \(403\)"):
            tab.login("cmkadmin", "cmk")
    assert asked.count(cmk_up._TRIAL_JS) == 1


@pytest.mark.parametrize(
    "case",
    [
        ("index.py", None, ""),
        ("trial_mode_selection.py", 0, "decided the trial mode selection"),
        ("trial_mode_selection.py", 1, "stays undecided"),
    ],
)
def test_every_run_decides_a_new_sites_trial_mode_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, int | None, str],
) -> None:
    """Over plain HTTP, --demo or not: the GUI starts at once. A refusal is a warning."""
    landing, result, said = case
    runner, _sent = _runner(tmp_path, {})
    runner.edition = "pro"
    posted: list[dict[str, str]] = []

    class Session:
        def __enter__(self) -> "Session":
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def post(self, url: str, data: dict[str, str], timeout: int) -> SimpleNamespace:  # noqa: ARG002
            posted.append(data)
            return SimpleNamespace(
                url=f"http://localhost/v300/check_mk/{landing}",
                text='<meta name="cmk-csrf-token" content="tok-1">',
                json=lambda: {"result_code": result},
            )

        def get(self, *_a: object, **_k: object) -> None:
            pass

    monkeypatch.setattr("requests.Session", Session)
    runner.decide_trial_gate()
    assert len(posted) == 1 + (result is not None)
    if result is not None:
        assert '"_csrf_token": "tok-1"' in posted[1]["request"]
    assert said in capsys.readouterr().err


def test_verify_only_leaves_the_trial_mode_selection_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--verify-only changes nothing on the site."""
    runner, _sent = _runner(tmp_path, {})
    runner.edition, runner.opts.verify_only = "pro", True
    monkeypatch.setattr("requests.Session", lambda: pytest.fail("logged in"))
    runner.decide_trial_gate()


def test_demo_shows_what_already_stood(tmp_path: Path) -> None:
    """A rerun on a kept setup skips everything: its pages are shown instead of nothing."""
    runner, _sent = _runner(tmp_path, {})
    shown: list[str] = []
    runner.demo = cast(
        "cmk_up.Demo", SimpleNamespace(show=lambda _s, _e, _kind, ident, _p: shown.append(ident))
    )
    for action, ident in (("skipped", "kept"), ("created", "new"), ("failed", "broken")):
        runner.record("host", ident, action)
    assert shown == ["kept", "new"]


def test_demo_shows_kept_bulk_hosts_by_name(tmp_path: Path) -> None:
    """Not the summary row "2 existing": no host has that name."""
    runner, _sent = _runner(tmp_path, {})
    shown: list[tuple[str, dict[str, str]]] = []
    runner.demo = cast(
        "cmk_up.Demo",
        SimpleNamespace(show=lambda _s, _e, _kind, ident, page: shown.append((ident, page))),
    )
    runner._bulk_existing([cmk_up.Host(name, "/cmk-up", "inline") for name in ("a", "b")], {})
    assert shown == [("a", {}), ("b", {})]
    assert runner.rows[-1].note == "bulk"


def test_service_groups_and_time_periods_are_typed_in_with_demo() -> None:
    """hybrid types them like host groups; REST adds a time period's ranges afterwards."""
    done: list[str] = []
    tab = SimpleNamespace(
        goto=lambda path, _narration: done.append(f"goto {path}"),
        type=lambda selector, text: done.append(f"type {selector} {text}"),
        click=lambda selector: done.append(f"click {selector}"),
    )
    cmk_up.GUI_RECIPES["time period"](cast("Any", tab), "never", {"alias": "Never"})
    cmk_up.GUI_RECIPES["service group"](cast("Any", tab), "sg_web", {"alias": "Web"})
    assert done == [
        "goto wato.py?mode=edit_timeperiod",
        "type input[name='timeperiod_p_name'] never",
        "type input[name='timeperiod_p_alias'] Never",
        f"click {cmk_up.SAVE}",
        "goto wato.py?mode=edit_service_group",
        "type input[name='name'] sg_web",
        "type input[name='alias'] Web",
        f"click {cmk_up.SAVE}",
    ]
    assert {"service group", "time period"} <= cmk_up.DEMO_GUI_KINDS["hybrid"]
