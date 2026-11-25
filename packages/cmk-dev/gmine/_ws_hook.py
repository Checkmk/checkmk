"""Claude Code hook of a gmine workspace: writes what the session is doing for gmine.

Run by Claude Code (the settings gmine passes with --settings) as
`python -I _ws_hook.py <state dir>`, with the hook's JSON on stdin and the workspace
name in GMINE_WS. Standard library only: it runs outside gmine's package.

Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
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
    "Stop": "done",
}
IDLE_NOTICE = "waiting for your input"  # Claude's idle reminder after it stopped


def _previous(path: str) -> str:
    try:
        with open(path) as f:
            return str(json.load(f).get("state", ""))
    except (OSError, ValueError, AttributeError):
        return ""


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
    path = os.path.join(sys.argv[1], f"{name}.json")
    if state == "waiting" and IDLE_NOTICE in message and _previous(path) == "done":
        return  # done stays done: the reminder only repeats it
    os.makedirs(sys.argv[1], exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump({"state": state, "message": message, "ts": time.time()}, f)
    os.replace(tmp, path)


if __name__ == "__main__":
    main()
