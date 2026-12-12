# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

"""What gmine keeps across runs: triage (pins, snoozes), watches, the event log, do-not-notify, pane layout, crash log, search history."""

from __future__ import annotations

import contextlib
import json
import os
import time
import traceback
from collections import deque
from typing import TYPE_CHECKING

from ._config import (
    CRASH_LOG,
    CRASH_LOG_MAX,
    DND_FILE,
    EVENTS_FILE,
    HIST_MAX,
    LAYOUT_FILE,
    MCV_LABEL,
    OTTER_GATE_CONSUMERS,
    OTTER_GATES,
    OTTER_LOCKS,
    OTTER_MARKS,
    OWNER_LABEL,
    SEARCH_HIST,
    TRIAGE_FILE,
    WATCH_FILE,
)
from ._netlog import rotate_log

if TYPE_CHECKING:
    from collections.abc import Iterable


def load_triage() -> dict:
    try:
        with open(TRIAGE_FILE) as f:
            d = json.load(f)
            return {
                "pinned": set(d.get("pinned", [])),
                "snoozed": dict(d.get("snoozed", {})),
                "auto": dict(d.get("auto", {})),
                "hands_off": set(d.get("hands_off", [])),
                "gated_off": dict(d.get("gated_off", {})),
            }
    except Exception:
        return {"pinned": set(), "snoozed": {}, "auto": {}, "hands_off": set(), "gated_off": {}}


def save_triage(triage: dict) -> None:
    try:
        os.makedirs(os.path.dirname(TRIAGE_FILE), exist_ok=True)
        with open(TRIAGE_FILE, "w") as f:
            json.dump(
                {
                    "pinned": sorted(triage["pinned"]),
                    "snoozed": triage["snoozed"],
                    "auto": triage.get("auto", {}),
                    "hands_off": sorted(triage.get("hands_off", ())),
                    "gated_off": triage.get("gated_off", {}),
                },
                f,
            )
    except Exception:
        pass


TRIAGE = load_triage()


def load_gates() -> dict[str, list[str]]:
    """{consumer: [producer, …]} from the otter workflows' gates.json (`ctrl+g`)."""
    try:
        with open(OTTER_GATES) as f:
            data = json.load(f)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): [str(p) for p in v] for k, v in data.items() if isinstance(v, list)}


def save_gates(gates: dict[str, list[str]]) -> None:
    """Write the gates of the consumers in @gates, keeping any other consumer's entry.

    Atomic (temp file + rename): the otter polls read this file every minute. Raises
    instead of overwriting a gates.json it cannot parse.
    """
    try:
        with open(OTTER_GATES) as f:
            current = json.load(f)
    except FileNotFoundError:
        current = {}
    if not isinstance(current, dict):
        raise TypeError(f"{OTTER_GATES} is not a JSON object; not overwriting it")
    merged = {**current, **{k: sorted(v) for k, v in gates.items()}}
    os.makedirs(os.path.dirname(OTTER_GATES), exist_ok=True)
    tmp = f"{OTTER_GATES}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({k: v for k, v in sorted(merged.items()) if v}, f, indent=1)
        os.replace(tmp, OTTER_GATES)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


_LOCKS_READ: dict[str, tuple[float, list[tuple[int, float, str]]]] = {}


def locks_signature() -> tuple:
    """(file, mtime) of every lock file: changes when a workflow starts or ends a run."""
    try:
        names = sorted(n for n in os.listdir(OTTER_LOCKS) if n.endswith(".json"))
    except OSError:
        return ()
    found = []
    for name in names:
        try:
            found.append((name, os.path.getmtime(os.path.join(OTTER_LOCKS, name))))
        except OSError:
            continue
    return tuple(found)


def _lock_entries(path: str) -> list[tuple[int, float, str]]:
    """[(change, expires, reason), …] of one lock file; another tool writes it, so
    anything malformed is skipped instead of trusted."""
    try:
        with open(path) as f:
            changes = json.load(f).get("changes")
    except Exception:
        return []
    entries = []
    for number, entry in changes.items() if isinstance(changes, dict) else ():
        try:
            if isinstance(entry, dict):
                entries.append(
                    (int(number), float(entry.get("expires") or 0), str(entry.get("reason", "")))
                )
        except TypeError, ValueError:
            continue
    return entries


def automation_locks() -> dict[int, list[tuple[str, str]]]:
    """{change: [(workflow, reason), …]} the otter workflows hold right now (🤖).

    One file per workflow, each re-read only when it changed; expired entries (a
    run that died without releasing) do not count."""
    now = time.time()
    held: dict[int, list[tuple[str, str]]] = {}
    for name, mtime in locks_signature():
        path = os.path.join(OTTER_LOCKS, name)
        cached = _LOCKS_READ.get(path)
        if cached is None or cached[0] != mtime:
            cached = _LOCKS_READ[path] = (mtime, _lock_entries(path))
        for number, expires, reason in cached[1]:
            if expires > now:
                held.setdefault(number, []).append((name.removesuffix(".json"), reason))
    return held


def run_locked(workflow: str) -> bool:
    """Whether @workflow's locks belong to one run that `K` may stop: gogootter's and
    the babysitters', which release them when the run ends — not a standing block
    list such as arch-watch's."""
    return any(workflow == c or workflow.startswith(f"{c}-") for c in OTTER_GATE_CONSUMERS)


def release_locks(workflow: str) -> None:
    """Drop @workflow's lock file, as its run does when it ends (`release_all`): a
    stopped run never gets there, and its locks would hold the chain for hours."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(OTTER_LOCKS, f"{workflow}.json"))


_MARKS_READ: dict[str, tuple[float, dict]] = {}


def _marks_file(name: str) -> dict:
    """One producer's marks file, re-read only when it changed: the detail pane asks
    on every render, and arch-watch rewrites the file once a minute."""
    path = os.path.join(OTTER_MARKS, f"{name}.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    cached = _MARKS_READ.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        data = {}
    data = data if isinstance(data, dict) else {}
    _MARKS_READ[path] = (mtime, data)
    return data


def revision_marks(revision: str) -> list[tuple[str, str, dict]]:
    """[(producer, label, mark)] for every mark an otter workflow wrote for @revision."""
    return [
        (name, label, mark)
        for name, label in mark_producers().items()
        for mark in (_marks_file(name).get("marks") or {}).get(revision) or []
    ]


def gate_waits(revision: str, project: str, branch: str, wip: bool) -> dict[str, list[str]]:
    """{consumer: [producer, …]} the gates still hold @revision back for: required,
    in the producer's scope, and not marked yet (the rule of otter's `Gates`)."""
    waits: dict[str, list[str]] = {}
    for consumer, producers in load_gates().items():
        for name in producers:
            data = _marks_file(name)
            scope = data.get("scope") or {}
            in_scope = (
                scope.get("project") in (None, project)
                and scope.get("branch") in (None, branch)
                and (scope.get("wip") is None or bool(scope["wip"]) == wip)
            )
            if in_scope and not (data.get("marks") or {}).get(revision):
                waits.setdefault(consumer, []).append(name)
    return waits


def mark_producers() -> dict[str, str]:
    """{producer: label} of every otter workflow that writes commit marks."""
    found = {}
    try:
        names = sorted(os.listdir(OTTER_MARKS))
    except OSError:
        return {}
    for file_name in names:
        if file_name.endswith(".json"):
            name = file_name.removesuffix(".json")
            found[name] = str(_marks_file(name).get("label") or name)
    return found


def auto_snoozed() -> dict:
    """{change: patchset} the +2 rule has already acted on — tolerates a TRIAGE dict
    built by hand (probes, older triage.json) that has no "auto" key yet."""
    return TRIAGE.setdefault("auto", {})


def hands_off() -> set[int]:
    """Changes no automation may touch (`L`): the otter babysitters and gogootter read
    them from triage.json and leave the change, and any chain rebase through it, alone."""
    return TRIAGE.setdefault("hands_off", set())


def gated_off() -> dict[str, list[int]]:
    """{gated change: [changes]} — the children and fork siblings `hands_off_gated`
    marked although the gated run doesn't carry them; lifted once that change merges."""
    return TRIAGE.setdefault("gated_off", {})


# ── Watches · event log · do-not-notify ──────────────────────────────────────
# Three pieces of one idea: gmine's ambient notifications are a quiet background
# (a review arrives, CI goes red), and on top of them you can ARM a watch — "tell
# me when test-gerrit finishes on #123" — which is loud precisely because you asked
# for that one thing. Everything either layer fires lands in the event log, so the
# news survives a faded banner, a restart, or an afternoon of do-not-notify.
#
# Every watchable event is read from data the reload already fetched: CI job states
# from the change's own comments, WIP/submittable from o=SUBMITTABLE, votes from
# o=DETAILED_LABELS, patchsets from the list query. Arming a watch costs no Gerrit
# request, and a hundred armed watches cost no more than none.

EVENT_LOG_MAX = 300  # entries kept in ~/.cache/gmine/events.jsonl

# What can be armed with N. The value is the menu label; the sub-picker (if any) fills
# a watch's `param`. Keep the keys stable — they are persisted in watches.json.
WATCH_KINDS = {
    "job": "CI job finished",
    "job-fail": "CI job fails",
    "ci-all": "all CI jobs done",
    "wip": "leaves WIP (→ active)",
    "ready": "becomes submittable",
    "auto": "submit when submittable 🚀",
    "merged": "merged",
    "abandoned": "abandoned",
    "ps": "new patchset",
    "comment": "any new comment",
    "reply": "someone replies to me",
    "vote": "a vote lands",
}
# Menu structure for the N picker: (group label, [kind, ...]). A group with one kind
# arms straight away; "job"/"job-fail"/"vote" then ask for their parameter.
WATCH_MENU = [
    ("CI", ["job", "job-fail", "ci-all"]),
    ("State", ["wip", "ready", "auto", "merged", "abandoned"]),
    ("Activity", ["ps", "comment", "reply"]),
    ("Votes", ["vote"]),
]


def load_watches() -> list[dict]:
    try:
        with open(WATCH_FILE) as f:
            return [
                w
                for w in json.load(f)
                if isinstance(w, dict)
                and w.get("kind") in WATCH_KINDS
                and isinstance(w.get("num"), int)
            ]
    except Exception:
        return []


def save_watches() -> None:
    try:
        os.makedirs(os.path.dirname(WATCH_FILE), exist_ok=True)
        with open(WATCH_FILE, "w") as f:
            json.dump(WATCHES, f)
    except Exception:
        pass


WATCHES: list[dict] = load_watches()


def watch_label(w: dict) -> str:
    """One-line description of an armed watch, for the row tooltip and the N menu."""
    kind, param = w.get("kind", ""), w.get("param") or ""
    base = WATCH_KINDS.get(kind, kind)
    if kind in ("job", "job-fail") and param:
        base = f"{param} {'fails' if kind == 'job-fail' else 'finishes'}"
    elif kind == "auto" and param:
        base = f"submit when submittable 🚀 (pick of #{param})"
    elif kind == "vote" and param:
        label, _, sign = param.partition(":")
        how = {"any": "vote lands", "pos": "+2 lands", "neg": "goes negative"}.get(sign, sign)
        base = f"{label} {how}"
    return base


def watched(num: int) -> list[dict]:
    return [w for w in WATCHES if w.get("num") == num]


def arm_watch(
    num: int, kind: str, param: str = "", subject: str = "", extra: dict | None = None
) -> bool:
    """Arm one watch. Returns False if this exact watch was already armed — for 🚀,
    any 🚀 on the change: one auto-submit per change, whoever armed it."""
    if any(
        w["num"] == num
        and w["kind"] == kind
        and (kind == "auto" or (w.get("param") or "") == param)
        for w in WATCHES
    ):
        return False
    WATCHES.append(
        {
            "num": num,
            "kind": kind,
            "param": param,
            "subject": subject,
            "at": time.time(),
            **(extra or {}),
        }
    )
    save_watches()
    return True


# 🚀 auto-submit watches are not edge-triggered like the rest (watch_fires never fires
# one): the app checks their gates on every full reload and acts. The two dicts below
# are its working state, mutated in place so every module sees the same object.
# AUTO_PRIMED: num -> signature of the reload whose gates all passed — it fires on the
# next one if nothing moved (the gate-12 window). AUTO_WAITING: num -> why not yet.
AUTO_PRIMED: dict[int, str] = {}
AUTO_WAITING: dict[int, list[str]] = {}


def auto_watches() -> list[dict]:
    return [w for w in WATCHES if w.get("kind") == "auto"]


def auto_nums() -> set[int]:
    return {w["num"] for w in WATCHES if w.get("kind") == "auto"}


def disarm_auto(nums: Iterable[int]) -> None:
    """Drop the 🚀 on each of `nums` (fired, failed, or landed by another's submit),
    leaving any ⏰ on them armed."""
    drop = set(nums)
    before = len(WATCHES)
    WATCHES[:] = [w for w in WATCHES if not (w.get("kind") == "auto" and w["num"] in drop)]
    for n in drop:
        AUTO_PRIMED.pop(n, None)
        AUTO_WAITING.pop(n, None)
    if len(WATCHES) != before:
        save_watches()


def disarm_watches(num: int) -> int:
    """Drop every watch on a change (what a second N on a watched row does)."""
    before = len(WATCHES)
    WATCHES[:] = [w for w in WATCHES if w.get("num") != num]
    AUTO_PRIMED.pop(num, None)
    AUTO_WAITING.pop(num, None)
    if len(WATCHES) != before:
        save_watches()
    return before - len(WATCHES)


# Labels a "vote lands" watch can be armed on.
WATCH_LABELS = ["Code-Review", "Verified", OWNER_LABEL, MCV_LABEL]


def watch_fires(w: dict, cur: dict, prev: dict) -> str:
    """The event line if this armed watch just fired, else "".

    `cur`/`prev` are the two notification snapshots — {"ci", "state", "votes", "ps",
    "unres", "reply", "status"} — so this is a pure function of what the reload
    already knows, and the tests can drive it without a Gerrit or an app.

    Everything here is edge-triggered against the previous reload: a watch fires on
    the *transition*, never on the standing value, or arming "becomes submittable" on
    an already-submittable change would fire on the very next tick.
    """
    num, kind = w.get("num"), w.get("kind", "")
    param = w.get("param") or ""
    jobs_now = cur["ci"].get(num, {})
    jobs_old = prev["ci"].get(num, {})

    if kind == "job":  # run -> any terminal state, for one job or any
        for job, st in jobs_now.items():
            if param and job != param:
                continue
            if st in ("ok", "fail") and jobs_old.get(job) == "run":
                return f"{job} {'✓ passed' if st == 'ok' else '✗ failed'}"
        return ""
    if kind == "job-fail":
        for job, st in jobs_now.items():
            if param and job != param:
                continue
            if st == "fail" and jobs_old.get(job) != "fail":
                return f"{job} ✗ failed"
        return ""
    if kind == "ci-all":  # the sweep is over: nothing left running
        if (
            jobs_now
            and not any(st == "run" for st in jobs_now.values())
            and any(st == "run" for st in jobs_old.values())
        ):
            bad = [j for j, st in jobs_now.items() if st == "fail"]
            return f"all CI done — {len(bad)} failed ✗" if bad else "all CI done ✓"
        return ""
    if kind == "wip":
        if prev["state"].get(num) == "WIP" and cur["state"].get(num, "WIP") != "WIP":
            return "left WIP — now active"
        return ""
    if kind == "ready":
        if cur["state"].get(num) == "ready" and prev["state"].get(num) != "ready":
            return "submittable ✓"
        return ""
    if kind in ("merged", "abandoned"):
        want = kind.upper()
        if cur["status"].get(num) == want and prev["status"].get(num) != want:
            return "merged ✓" if kind == "merged" else "abandoned"
        return ""
    if kind == "ps":
        now_ps, old_ps = cur["ps"].get(num), prev["ps"].get(num)
        if now_ps is not None and old_ps is not None and now_ps != old_ps:
            return f"new patchset PS{now_ps}"
        return ""
    if kind == "comment":
        now_u, old_u = cur["unres"].get(num), prev["unres"].get(num)
        if now_u is not None and old_u is not None and now_u > old_u:
            return f"new comment ({now_u} unresolved)"
        return ""
    if kind == "reply":
        if cur["reply"].get(num) and not prev["reply"].get(num):
            return "awaiting your reply ↩"
        return ""
    if kind == "vote":
        label, _, sign = param.partition(":")
        now_v, old_v = cur["votes"].get(num, {}).get(label), prev["votes"].get(num, {}).get(label)
        if now_v is None or old_v is None or now_v == old_v:
            return ""
        if sign == "neg" and now_v >= 0:
            return ""
        if sign == "pos" and now_v < 2:
            return ""
        return f"{label} {now_v:+d}"
    return ""


# ── the event log ────────────────────────────────────────────────────────────
EVENT_LOG: deque = deque(maxlen=EVENT_LOG_MAX)


def load_events() -> None:
    EVENT_LOG.clear()
    try:
        with open(EVENTS_FILE) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and "ts" in e:
                    EVENT_LOG.append(e)
    except Exception:
        pass


def save_events() -> None:
    try:
        os.makedirs(os.path.dirname(EVENTS_FILE), exist_ok=True)
        with open(EVENTS_FILE, "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in EVENT_LOG)
    except Exception:
        pass


def log_event(
    kind: str, title: str, body: str = "", num: int | None = None, prio: bool = False
) -> dict:
    """Record something that happened. `prio` = an armed watch fired, which is what
    puts the ▌ marker on the row and the count on the tab until you look at it."""
    e = {
        "ts": time.time(),
        "kind": kind,
        "title": title,
        "body": body,
        "num": num,
        "prio": bool(prio),
        "seen": False,
    }
    EVENT_LOG.append(e)
    save_events()
    if e["prio"]:
        refresh_alerts()
    return e


load_events()


# Derived from the log rather than stored: one source of truth, and persisting the log
# persists the markers. Cached because _row asks per row and the log holds 300 entries.
_ALERTS: set = set()


def watched_nums() -> set:
    return {w["num"] for w in WATCHES}


def alerts() -> set:
    """Changes with a fired watch you haven't looked at yet (the ▌ marker)."""
    return _ALERTS


def refresh_alerts() -> set:
    global _ALERTS
    _ALERTS = {e["num"] for e in EVENT_LOG if e.get("prio") and not e.get("seen") and e.get("num")}
    return _ALERTS


def ack_alerts(num: int | None = None) -> bool:
    """Mark events seen — one change's (you opened it) or all of them (you read the log)."""
    hit = False
    for e in EVENT_LOG:
        if not e.get("seen") and (num is None or e.get("num") == num):
            e["seen"] = True
            hit = True
    if hit:
        save_events()
        refresh_alerts()
    return hit


def ack_closed(nums: set) -> bool:
    """Mark the 🚀 events of changes that have closed seen: a merged or abandoned change
    asks nothing more of you, and has no row left to open to clear its ▌ and badge
    count. Fired watches stay — you asked for those by name."""
    hit = False
    for e in EVENT_LOG:
        if not e.get("seen") and e.get("kind") == "auto" and e.get("num") in nums:
            e["seen"] = True
            hit = True
    if hit:
        save_events()
        refresh_alerts()
    return hit


# ── do-not-notify ────────────────────────────────────────────────────────────
# Deliberately NOT part of triage.json: that file is per-change (pins, snoozes) and
# this is a global mute. It is persisted rather than in-memory because "until I
# re-enable it" has to mean exactly that — a restart must not quietly un-mute you.
def load_dnd() -> float | None:
    """None = notifications on · 0 = muted until re-enabled · >0 = muted until epoch."""
    try:
        with open(DND_FILE) as f:
            v = json.load(f).get("until")
        return None if v is None else float(v)
    except Exception:
        return None


def save_dnd(until: float | None) -> None:
    try:
        os.makedirs(os.path.dirname(DND_FILE), exist_ok=True)
        with open(DND_FILE, "w") as f:
            json.dump({"until": until}, f)
    except Exception:
        pass


DND_UNTIL = load_dnd()


def dnd_active() -> bool:
    """True while ambient notifications are muted; expires a timed mute in passing."""
    global DND_UNTIL
    if DND_UNTIL is None:
        return False
    if DND_UNTIL and time.time() >= DND_UNTIL:
        DND_UNTIL = None
        save_dnd(None)
        return False
    return True


def set_dnd(until: float | None) -> None:
    global DND_UNTIL
    DND_UNTIL = until
    save_dnd(until)


refresh_alerts()


def dnd_label() -> str:
    """Footer chip: 🔕 (indefinite) or 🔕47m (timed). Empty when notifications are on."""
    if not dnd_active():
        return ""
    if not DND_UNTIL:
        return "🔕"
    left = max(0, int(DND_UNTIL - time.time()))
    return "🔕" + (f"{left // 3600}h" if left >= 3600 else f"{left // 60}m")


# Pane widths dragged with the mouse. Kept out of the config file on purpose: that one
# is yours, hand-written and commented, and a drag is not an edit you asked to make to
# it. The [ui] widths stay the defaults, this only overrides them — double-clicking a
# splitter drops the override and the config value is back in charge.
def load_layout() -> dict:
    try:
        with open(LAYOUT_FILE) as f:
            return {k: v for k, v in json.load(f).items() if isinstance(v, (int, float))}
    except Exception:
        return {}


def save_layout() -> None:
    try:
        os.makedirs(os.path.dirname(LAYOUT_FILE), exist_ok=True)
        with open(LAYOUT_FILE, "w") as f:
            json.dump(LAYOUT, f)
    except Exception:
        pass


LAYOUT = load_layout()


def log_crash(exc: BaseException) -> None:
    """Append an unhandled-exception traceback to the crash log (best-effort)."""
    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        rotate_log(CRASH_LOG, CRASH_LOG_MAX)
        with open(CRASH_LOG, "a") as f:
            f.write("\n===== {} =====\n".format(time.strftime("%Y-%m-%d %H:%M:%S")))
            f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            # Textual's WorkerFailed carries no traceback of its own: the worker's
            # exception, with the line that raised, is in `.error`
            if isinstance(inner := getattr(exc, "error", None), BaseException):
                f.write(
                    "".join(traceback.format_exception(type(inner), inner, inner.__traceback__))
                )
    except Exception:
        pass


def log_exit(reason: str) -> None:
    """One breadcrumb line in the crash log for an exit that is NOT a traceback.

    The window closing takes the terminal (and anything printed to it) along, so an
    exit that bypasses log_crash — a hangup, a SystemExit raised mid-session, a quit
    binding, a native fault — used to leave no trace at all. One line per exit is
    cheap and tells "gmine crashed" apart from "gmine was closed"."""
    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        with open(CRASH_LOG, "a") as f:
            f.write("--- {} exit: {}\n".format(time.strftime("%Y-%m-%d %H:%M:%S"), reason))
    except Exception:
        pass


def load_search_history() -> list:
    try:
        with open(SEARCH_HIST) as f:
            return json.load(f)
    except Exception:
        return []


def save_search_history(q: str) -> None:
    hist = [q] + [h for h in load_search_history() if h != q]
    try:
        os.makedirs(os.path.dirname(SEARCH_HIST), exist_ok=True)
        with open(SEARCH_HIST, "w") as f:
            json.dump(hist[:HIST_MAX], f)
    except Exception:
        pass
