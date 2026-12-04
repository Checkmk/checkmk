# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Claude Code hook of a gmine workspace: writes what the session is doing for gmine.

Run by Claude Code (the settings gmine passes with --settings) as
`python -I _ws_hook.py <state dir>`, with the hook's JSON on stdin and the workspace
name in GMINE_WS. Standard library only: it runs outside gmine's package.
"""

from __future__ import annotations

import json
import os
import sys
import time

STATES = {
    "UserPromptSubmit": "busy",
    "PostToolUse": "busy",  # a granted permission: working again
    "Notification": "waiting",
    "Stop": "done",  # busy while background work it started runs: that wakes it again
}
IDLE_NOTICE = "waiting for your input"  # Claude's idle reminder after it stopped
ACTIVE = ("running", "pending")  # a background task's status while it runs (none: running)


def _after_stop(path: str) -> bool:
    """Whether the last report came from a Stop (done, or busy on background work)."""
    try:
        with open(path) as f:
            last = json.load(f)
        return bool(last.get("event") == "Stop" or last.get("state") == "done")
    except (OSError, ValueError, AttributeError):
        return False


def main() -> None:
    name = os.environ.get("GMINE_WS", "")
    if not name or len(sys.argv) < 2:
        return
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    kind = str(event.get("hook_event_name", ""))
    if not (state := STATES.get(kind)):
        return
    message = str(event.get("message") or "") if kind == "Notification" else ""
    background = event.get("background_tasks") if kind == "Stop" else None
    names = [
        str(t.get("description") or t.get("type") or "task")
        for t in (background if isinstance(background, list) else [])
        if isinstance(t, dict) and t.get("status", "running") in ACTIVE
    ]
    if names:
        state = "busy"
        message = f"waiting for {len(names)} background task(s): {', '.join(names)}"
    path = os.path.join(sys.argv[1], f"{name}.json")
    if kind == "PostToolUse" and _after_stop(path):
        return  # the background work's own tool calls: the Stop's record says what runs
    if state == "waiting" and IDLE_NOTICE in message and _after_stop(path):
        return  # the reminder repeats the Stop; without one (Esc, API error) it is news
    os.makedirs(sys.argv[1], exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump({"state": state, "event": kind, "message": message, "ts": time.time()}, f)
    os.replace(tmp, path)


if __name__ == "__main__":
    main()
