# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="type-arg"

"""The request log: every Gerrit interaction counted, optionally written to net.log, and tallied by `gmine --net-stats`."""

from __future__ import annotations

import os
import re
import time
from collections import deque

from ._config import CFG, NET_LOG, NET_LOG_MAX

# ----------------------------------------------------------------- request log
# Counting is ALWAYS on (a few dict updates per request — the rates show up in the
# subtitle and in --net-stats). Writing the tailable log file is opt-in: `net_log =
# true` in the config, GMINE_NETLOG=1 or --net-log (NET_LOG_ON / NET_LOG live with
# the other config-derived settings below). With it on, every request, cache hit and
# skipped probe lands in one file, so "what is gmine actually asking Gerrit for?" is
# answerable without a debugger:
#
#   tail -f ~/.cache/gmine/net.log        # live
#   gmine --net-stats                     # tally by endpoint + per-hour history
NET_WINDOWS = (60, 300, 900)  # rate windows reported everywhere: 1m / 5m / 15m
NET_KINDS = {"GET", "POST", "PUT", "DELETE", "ssh"}  # real round-trips (what gets counted)
_NET_EVENTS: deque = deque(maxlen=5000)  # (ts, kind) — pruned to the widest rate window
_NET_TOTALS: dict[str, int] = {}  # kind -> count this session
_NET_PATHS: dict[str, list] = {}  # endpoint -> [count, total ms] this session
_NET_WRITES = 0  # writes since the last size check (rotation)


def _endpoint(target: str) -> str:
    """Collapse a request target into something groupable: change numbers become N,
    a query string is kept (truncated) because for `changes/?q=…` it *is* the endpoint."""
    t = re.sub(r"\b\d{4,}\b", "N", target)
    head, sep, q = t.partition("?")
    return f"{head}?{q[:40]}" if sep else t


def net_rates(now: float | None = None) -> dict:
    """{'1m': n, '5m': n, '15m': n, 'total': n} — Gerrit interactions per window."""
    now = now if now is not None else time.time()
    events = list(_NET_EVENTS)
    total = sum(_NET_TOTALS.values())
    out = {f"{w // 60}m": sum(1 for ts, _ in events if now - ts <= w) for w in NET_WINDOWS}
    out["total"] = total
    return out


def rotate_log(path: str, limit: int) -> None:
    """Keep one previous generation of `path` and start over once it exceeds `limit`."""
    try:
        if os.path.getsize(path) < limit:
            return
        os.replace(path, path + ".1")
    except OSError:  # missing file / unwritable dir — nothing to rotate
        pass


def netlog(kind: str, target: str, ms: float | None = None, note: str = "") -> None:
    """Record one Gerrit interaction: always counted, written to NET_LOG when enabled.

    Never raises — instrumentation must not break a fetch."""
    global _NET_WRITES
    if kind in NET_KINDS:  # annotations (hit/probe/reload/stats) are log-only
        now = time.time()
        _NET_EVENTS.append((now, kind))
        horizon = now - NET_WINDOWS[-1]  # keep the window small: net_rates runs 1×/s
        while _NET_EVENTS and _NET_EVENTS[0][0] < horizon:
            _NET_EVENTS.popleft()
        _NET_TOTALS[kind] = _NET_TOTALS.get(kind, 0) + 1
        ent = _NET_PATHS.setdefault(_endpoint(target), [0, 0.0])
        ent[0] += 1
        ent[1] += ms or 0.0
    if not NET_LOG_ON:
        return
    try:
        if _NET_WRITES % 256 == 0:  # stat once per 256 lines, not per line
            os.makedirs(os.path.dirname(NET_LOG), exist_ok=True)
            rotate_log(NET_LOG, NET_LOG_MAX)
        _NET_WRITES += 1
        dur = f"{ms:7.0f}ms" if ms is not None else " " * 9
        with open(NET_LOG, "a") as f:
            # Full date, not just the clock: the log outlives a day (and several
            # gmine restarts), so "how many requests yesterday" is otherwise
            # unanswerable — hours from different days look identical, and a
            # restart is the only hint that midnight passed.
            f.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} {kind:<8}{dur}  {target}"
                f"{'  · ' + note if note else ''}\n"
            )
    except Exception:
        pass


NET_LOG_ON = bool(int(os.environ.get("GMINE_NETLOG", "0") or 0)) or bool(CFG.get("net_log", False))


def net_stats_report(path: str | None = None) -> str:
    """Tally the request log: busiest endpoints, kinds, and requests per hour.

    Reads the file (plus its rotated .1) rather than the in-memory counters, so it
    works from another terminal while gmine is running."""
    path = path or NET_LOG
    lines: list[str] = []
    for p in (path + ".1", path):
        try:
            with open(p) as f:
                lines += f.read().splitlines()
        except OSError:
            continue
    if not lines:
        return (
            f"no request log at {path}\n"
            "enable it with `net_log = true` in ~/.config/gmine.toml, "
            "GMINE_NETLOG=1, or `gmine --net-log`"
        )
    kinds: dict[str, int] = {}
    paths: dict[str, list] = {}
    hours: dict[tuple[str, str], int] = {}  # (day, "HH:00") -> count
    days: dict[str, dict[str, int]] = {}
    for ln in lines:
        fields = ln.split()
        if len(fields) < 3:
            continue
        day = ""
        if len(fields[0]) == 10 and fields[0][4] == "-":  # dated line; logs written before
            day, fields = fields[0], fields[1:]  # the date was added carry a bare clock
            if len(fields) < 3:
                continue
        stamp, kind = fields[0], fields[1]
        if kind not in NET_KINDS:
            continue
        ms = float(fields[2][:-2]) if fields[2].endswith("ms") else 0.0
        target = " ".join(fields[3:]).split("  · ")[0]
        kinds[kind] = kinds.get(kind, 0) + 1
        ent = paths.setdefault(f"{kind} {_endpoint(target)}", [0, 0.0])
        ent[0] += 1
        ent[1] += ms
        label = day or "(undated)"
        per_day = days.setdefault(label, {})
        per_day[kind] = per_day.get(kind, 0) + 1
        hkey = (label, stamp[:2] + ":00")
        hours[hkey] = hours.get(hkey, 0) + 1
    total = sum(kinds.values())
    out = [
        f"{total} requests logged  ({', '.join(f'{k} {v}' for k, v in sorted(kinds.items()))})",
        "",
        "per day:",
    ]
    for day, ks in sorted(days.items()):
        out.append(
            f"  {day:<12} {sum(ks.values()):>6}   "
            f"{', '.join(f'{k} {v}' for k, v in sorted(ks.items()))}"
        )
    if "(undated)" in days:
        out.append("  (undated = written before gmine stamped the date; clock only)")
    out += ["", "busiest endpoints:"]
    for key, (n, ms) in sorted(paths.items(), key=lambda kv: -kv[1][0])[:20]:
        out.append(f"  {n:>6}  {ms / max(n, 1):>6.0f}ms avg  {key}")
    # Per-hour for the most recent day only. Summing 14:00 across every day in the
    # log into one bar is what made this section useless once the log spanned days.
    if days:
        last = max(days)  # dated days sort above "(undated)"
        rows = sorted((h, n) for (d, h), n in hours.items() if d == last)
        scale = max(1, sum(n for _, n in rows) // 240 or 1)
        out += ["", f"per hour ({last}):" if last != "(undated)" else "per hour:"]
        for h, n in rows:
            out.append(f"  {h}  {n:>6}  {'█' * min(60, n // scale)}")
    return "\n".join(out)
