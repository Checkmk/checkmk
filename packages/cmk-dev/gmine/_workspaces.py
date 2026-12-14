# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="type-arg"

"""Workspaces: local Checkmk clones, each bound to one branch, that gmine hands a change and a task to; the task runs as a Claude Code session in one window of the tmux session `gmine-ws`.

What a session is doing comes from Claude Code's own hooks (_ws_hook.py writes
~/.cache/gmine/ws/<name>.json), whether it still runs from `tmux list-windows`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._changes import backports_in, branch_rank, ci_jobs, cur_ps, gerrit_url, topic_key
from ._config import (
    TICKET_RE,
    WORKSPACE_CLAUDE,
    WORKSPACE_FILE,
    WORKSPACE_PROMPTS,
    WORKSPACE_SETTINGS,
    WORKSPACE_STATE_DIR,
    WORKSPACE_TERMINAL,
    WORKSPACE_TERMINAL_LOG,
    WORKSPACES_CFG,
)
from ._desktop import raise_window

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import IO

SESSION = "gmine-ws"  # the tmux session; one window per workspace, named after it
TERMINAL_APP_ID = "gmine-ws"  # the terminal window attached to it
HOOK_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_ws_hook.py")
# a tmux window name: a letter first (a number targets a window index), no "." (pane)
# or ":" (window)
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
TARGET = f"={SESSION}"  # the session, matched exactly (not as a prefix)
POLL = 2.0  # seconds between looks at the sessions (local files and one tmux call)
# a terminal that can't start (an option it doesn't know) exits within this; one still
# running after it is the window
TERMINAL_STARTUP_SECONDS = 1.0
TERMINAL_SAID_MAX = 300  # characters of what it said that are put in the toast


@dataclass(frozen=True)
class Workspace:
    name: str
    path: str
    branch: str


def parse_workspaces(raw: Sequence[dict]) -> tuple[list[Workspace], list[str]]:
    """The `[[workspaces]]` entries that name, place and bind a workspace, and why each
    other one was left out (also on stderr; the app shows them once it is up)."""
    found: list[Workspace] = []
    rejected: list[str] = []
    for entry in raw:
        name, path, branch = (str(entry.get(k) or "") for k in ("name", "path", "branch"))
        if not name or not path or not branch:
            rejected.append(f"ignoring workspace {entry}: needs name, path and branch")
        elif not NAME.fullmatch(name):
            rejected.append(
                f"ignoring workspace {name!r}: a name starts with a letter, then letters,"
                " digits, - or _ (it names a tmux window)"
            )
        elif any(w.name == name for w in found):
            rejected.append(f"ignoring the second workspace named {name}")
        else:
            found.append(Workspace(name, os.path.expanduser(path), branch))
    for why in rejected:
        print(f"gmine: {why}", file=sys.stderr)
    return found, rejected


WORKSPACES, REJECTED = parse_workspaces(WORKSPACES_CFG)


# ----------------------------------------------------------------------- tasks

TASKS = {
    "comments": "Address the unresolved comments",
    "ci": "Fix the failed CI jobs",
    "rebase": "Rebase and resolve the conflicts",
    "review": "Review it (findings as draft comments)",
    "backpick": "Backpick it to a stable branch",
    "prompt": "Just open Claude Code, I'll type the prompt",
}
_CHECKED_OUT = "Gerrit change {url} ({subject}), patchset {ps}, is checked out here. "
_PUSH = (
    "push it to Gerrit as a new patchset of the change, without marking it WIP: it stays"
    " as it was for its reviewers."
)
# Goals, not commands: how to commit, push, name topics and review is the user's own
# instructions' business (CLAUDE.md, skills), which a prompt must not override.
PROMPTS = {
    "comments": _CHECKED_OUT
    + "Address its unresolved review comments: change the code where a comment is right, "
    "run the affected tests, and "
    + _PUSH
    + " Reply to every comment as a draft: what you changed, or why you disagree.",
    "ci": _CHECKED_OUT
    + "These CI jobs failed on it: {jobs}. Find out why and fix what the change broke, "
    "run the affected tests, and "
    + _PUSH
    + " If a failure has nothing to do with the change (flaky, infrastructure), say so "
    "instead of changing code.",
    "rebase": _CHECKED_OUT
    + "It conflicts with its branch. Rebase it onto the current head of {branch}, resolve "
    "the conflicts, run the affected tests, and " + _PUSH,
    "review": _CHECKED_OUT
    + "Review it for correctness, design and tests. Leave your findings as draft comments "
    "on the change. Do not change the code and do not push.",
    "backpick": "Backpick Gerrit change {source_url} ({subject}) from {source_branch} to "
    "{branch}. Its commit is fetched as {sha}; this clone is on the new branch "
    "{local_branch}, made from origin/{branch}. Pick it with `werk cherry-pick` (it keeps "
    "the commit message and the Change-Id) and resolve conflicts with the backport skill. "
    "Run the affected tests and push it to Gerrit for {branch} with the topic "
    "{local_branch} (gmine ties the pick to the original by it): ready for review when the "
    "pick applied cleanly (no conflict, the original's diff), WIP when you had to adapt it.",
}
LIMITS = (
    " Follow your own instructions (CLAUDE.md, skills) for how to commit, push and review;"
    " this task only adds limits: never vote, publish drafts, submit or abandon, never"
    " take a change out of WIP, and never deploy to a site (no cmk-dev-deploy, no omd)."
)
# What the agent may not run, on top of the prompt (best effort: rule matching is
# Claude Code's, and REST calls through curl are not covered).
DENY = [
    "Bash(*cmk-dev-deploy*)",
    "Bash(omd:*)",
    "Bash(sudo:*)",
    "Bash(*%submit*)",
    "Bash(*%ready*)",
    "Bash(*publish-comments*)",
    "Bash(*-o ready*)",
    "Bash(*-o submit*)",
    "Bash(*push-option*)",
    "Bash(*gerrit review*)",
]


def is_mine(ch: dict, me: str | None) -> bool:
    return bool(me) and (ch.get("owner") or {}).get("username") == me


def suggested_task(ch: dict, ex: dict, me: str | None) -> str:
    """The task a change asks for: a review when it is someone else's, else what blocks it."""
    if not is_mine(ch, me):
        return "review"
    if ex.get("conflict"):
        return "rebase"
    if any(job.get("state") == "fail" for job in ci_jobs(ch).values()):
        return "ci"
    return "comments"


def backpick_targets(ch: dict, pool: Sequence[dict]) -> list[str]:
    """The release branches below the change's that have a workspace and no pick of it
    yet, newest first."""
    rank = branch_rank(ch.get("branch") or "")
    picked = {
        c.get("branch") for c in backports_in(ch, list(pool)) if c.get("status") != "ABANDONED"
    }
    return sorted(
        {
            w.branch
            for w in WORKSPACES
            if branch_rank(w.branch)[0] == 1
            and branch_rank(w.branch) < rank
            and w.branch not in picked
        },
        key=branch_rank,
        reverse=True,
    )


def tasks_for(ch: dict, ex: dict, me: str | None, pool: Sequence[dict]) -> list[str]:
    """The tasks a workspace can take on for the change, the suggested one first and a
    session without a prompt last. Of the ready-made tasks only a review on someone
    else's change: the others push to it."""
    tasks = []
    own = any(w.branch == ch.get("branch") for w in WORKSPACES)
    if own:
        tasks = ["comments", "ci", "rebase", "review"] if is_mine(ch, me) else ["review"]
    if backpick_targets(ch, pool):
        tasks.append("backpick")
    first = suggested_task(ch, ex, me)
    return sorted(tasks, key=lambda t: t != first) + (["prompt"] if own else [])


def pick_source(ch: dict, target: str, pool: Sequence[dict]) -> dict:
    """What a backpick to @target picks: the pick on the nearest branch above it when one
    is loaded (2.4.0 from the 2.5.0 pick, whose code is closer), else the change."""
    above = [
        c
        for c in backports_in(ch, list(pool))
        if c.get("status") != "ABANDONED"
        and branch_rank(c.get("branch") or "") > branch_rank(target)
    ]
    return min([ch, *above], key=lambda c: branch_rank(c.get("branch") or ""))


def pick_branch(ch: dict, target: str, me: str | None) -> str:
    """The local branch and topic of a backpick, `sandbox/<me>/<target>/<slug>`: the
    original's topic slug, so gmine ties even an adapted pick to it, else its ticket,
    else its number."""
    key = topic_key(ch)
    ticket = TICKET_RE.search(f"{ch.get('subject', '')}\n{ch.get('commitMessage', '')}")
    slug = key[1] if key else ticket.group(0) if ticket else str(ch.get("number"))
    return f"sandbox/{me or 'gmine'}/{target}/{slug}"


def change_ref(num: int, ps: int) -> str:
    return f"refs/changes/{num % 100:02d}/{num}/{ps}"


def prompt(task: str, fields: dict) -> str:
    template = WORKSPACE_PROMPTS.get(task) or PROMPTS[task]
    try:
        return template.format(**fields) + LIMITS
    except KeyError, IndexError, ValueError:  # a placeholder the config got wrong
        return PROMPTS[task].format(**fields) + LIMITS


# ------------------------------------------------------- who works on what, live

ASSIGNED: dict[str, dict] = {}  # workspace -> {num, ps, task, branch, subject, started}
PENDING: set[str] = set()  # workspaces a dispatch is setting up right now
_TMUX = asyncio.Lock()  # one look-then-start at a time: two new-sessions collide
LIVE: dict[str, tuple[str, str]] = {}  # workspace -> (state, message), as last polled


def load_assignments() -> dict[str, dict]:
    try:
        with open(WORKSPACE_FILE) as f:
            data = json.load(f)
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        return {}


def save_assignments() -> None:
    try:
        os.makedirs(os.path.dirname(WORKSPACE_FILE), exist_ok=True)
        with open(WORKSPACE_FILE, "w") as f:
            json.dump(ASSIGNED, f)
    except OSError:
        pass


ASSIGNED.update(load_assignments())


def hook_path(name: str) -> str:
    return os.path.join(WORKSPACE_STATE_DIR, f"{name}.json")


def read_hook(name: str) -> dict:
    try:
        with open(hook_path(name)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def clear_hook(name: str) -> None:
    try:
        os.remove(hook_path(name))
    except OSError:
        pass


def state_of(name: str) -> tuple[str, str]:
    """(state, message): free, busy, waiting (a question or a permission for you) or
    done (look at it, then release it). A session that has not reported yet is busy,
    unless it started without a prompt: that one waits for yours."""
    job = ASSIGNED.get(name)
    if not job:
        return "free", ""
    hook = read_hook(name)
    if float(hook.get("ts") or 0) < float(job.get("started") or 0):  # left from before
        return ("waiting", "type your prompt") if job.get("task") == "prompt" else ("busy", "")
    return str(hook.get("state") or "busy"), str(hook.get("message") or "")


def working_on() -> dict[int, tuple[str, str]]:
    """{change: (workspace, state)} from the last poll."""
    return {
        int(job["num"]): (name, LIVE.get(name, ("busy", ""))[0])
        for name, job in ASSIGNED.items()
        if str(job.get("num", "")).isdigit()
    }


NEEDS_YOU = ("waiting", "done")


async def poll() -> dict[str, tuple[str, str]]:
    """Every workspace's (state, message) now, kept in LIVE; an assignment whose tmux
    window is gone (the session was ended) is dropped - not one started after the look,
    nor one tmux could not tell about."""
    looked = time.time()
    alive = await windows()
    gone = [
        name
        for name, job in ASSIGNED.items()
        if name not in (alive or ())
        and name not in PENDING
        and float(job.get("started") or 0) < looked
    ]
    if alive is not None and gone:
        for name in gone:
            ASSIGNED.pop(name, None)
            clear_hook(name)
        save_assignments()
    LIVE.clear()
    LIVE.update({w.name: state_of(w.name) for w in WORKSPACES})
    return dict(LIVE)


# ------------------------------------------------------------------ processes


async def _run(*argv: str, seconds: float = 30) -> tuple[int, str]:
    """(exit code, stdout and stderr); 127 when the program is missing, 124 on timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as e:
        return 127, str(e)
    try:
        async with asyncio.timeout(seconds):
            out, _ = await proc.communicate()
    except TimeoutError:
        return 124, f"{argv[0]} did not answer within {seconds:g} s"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return proc.returncode or 0, out.decode(errors="replace")


async def git(ws: Workspace, *args: str) -> tuple[int, str]:
    return await _run("git", "-C", ws.path, *args, seconds=300)


async def windows() -> set[str] | None:
    """The workspace windows tmux runs (empty: no session); None when tmux is not
    installed or did not answer."""
    rc, out = await _run("tmux", "list-windows", "-t", TARGET, "-F", "#{window_name}")
    if rc == 0:
        return set(out.split())
    return set() if rc == 1 else None  # 1: no server or no session


def window(name: str) -> str:
    """The workspace's window as a tmux target. Only for a window known to exist: tmux
    takes an exact name first, else a prefix (b2 would hit b25)."""
    return f"{TARGET}:{name}"


async def start_window(ws: Workspace, argv: list[str]) -> tuple[int, str]:
    command = shlex.join(argv)
    async with _TMUX:  # what runs is looked at here, not before the minutes of git
        alive = await windows()
        if alive is None:
            return 1, "tmux did not answer"
        if not alive:
            return await _run(
                "tmux", "new-session", "-d", "-s", SESSION, "-n", ws.name, "-c", ws.path, command
            )
        if ws.name in alive:
            target = window(ws.name)
            return await _run("tmux", "respawn-window", "-k", "-t", target, "-c", ws.path, command)
        return await _run(
            "tmux", "new-window", "-d", "-t", f"{TARGET}:", "-n", ws.name, "-c", ws.path, command
        )


async def select_window(name: str) -> bool:
    return (await _run("tmux", "select-window", "-t", window(name)))[0] == 0


def terminal_argv() -> list[str]:
    """The command that opens a terminal attached to the tmux session: `workspace_terminal`
    with {app_id} and {title} filled in, then `tmux attach`. Empty when the setting is empty or
    can't be parsed."""
    try:
        words = shlex.split(WORKSPACE_TERMINAL)
    except ValueError:  # an unbalanced quote
        return []
    if not words:
        return []
    words = [w.replace("{app_id}", TERMINAL_APP_ID).replace("{title}", SESSION) for w in words]
    words[0] = os.path.expanduser(words[0])  # the program: ~/bin/myterm
    return [*words, "tmux", "attach", "-t", SESSION]


def _open_terminal_log() -> IO[bytes] | None:
    """The file the terminal's stderr goes to, emptied for this start; None if there is none."""
    try:
        os.makedirs(os.path.dirname(WORKSPACE_TERMINAL_LOG), exist_ok=True)
        return open(WORKSPACE_TERMINAL_LOG, "w+b")
    except OSError:
        return None


def _terminal_said(log: IO[bytes] | None) -> str:
    """The last line the terminal wrote, as ": <line>"; empty when it wrote none."""
    if log is None:
        return ""
    log.seek(0)
    lines = [ln.strip() for ln in log.read().decode(errors="replace").splitlines() if ln.strip()]
    return f": {lines[-1][:TERMINAL_SAID_MAX]}" if lines else ""  # it ends up in a toast


def _start_terminal(argv: list[str]) -> str:
    """Start the terminal; "" when it is up, else why it isn't. A terminal still running
    after TERMINAL_STARTUP_SECONDS is the window; one that exited at once with an error
    (an option it doesn't know) is reported with the last line it said.

    Its stderr goes to a file, not a pipe: the terminal outlives gmine, and a pipe nobody
    reads any more kills it on its next warning (the write raises SIGPIPE)."""
    log = _open_terminal_log()
    try:
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=log or subprocess.DEVNULL,
                start_new_session=True,
                env={k: v for k, v in os.environ.items() if k != "TMUX"},  # gmine run in tmux
            )
        except OSError as e:
            return f"{argv[0]} didn't start: {e}"
        try:
            code = proc.wait(timeout=TERMINAL_STARTUP_SECONDS)
        except subprocess.TimeoutExpired:
            return ""
        if code == 0:  # e.g. Terminator, handing the window to the instance already running
            return ""
        return f"{argv[0]} exited with {code}" + _terminal_said(log)
    finally:
        if log:
            log.close()  # the terminal has its own descriptor


async def show_terminal() -> str:
    """Bring the terminal attached to the tmux session to the front, or open one
    (`workspace_terminal`). "" when it is showing, else why it can't be."""
    rc, clients = await _run("tmux", "list-clients", "-t", TARGET)
    if rc == 0 and clients.strip():
        # by class, then by title (Terminator can't set a class); no window to raise is not
        # an error: without the shell extension nothing can be raised, and the session's
        # window is already selected in the terminal that is attached
        await asyncio.to_thread(raise_window, [TERMINAL_APP_ID], [SESSION])
        return ""
    argv = terminal_argv()
    if not argv:
        return "workspace_terminal is empty or not a valid command"
    if not shutil.which(argv[0]):
        return f"{argv[0]} is not installed"
    return await asyncio.to_thread(_start_terminal, argv)


async def release(name: str) -> None:
    """End the workspace's session and forget its task."""
    if name in (await windows() or ()):
        await _run("tmux", "kill-window", "-t", window(name))
    ASSIGNED.pop(name, None)
    clear_hook(name)
    save_assignments()
    LIVE[name] = ("free", "")


async def dirty(ws: Workspace) -> str:
    """Why the clone can't take a change now (uncommitted changes, an unfinished
    rebase, merge or pick), or ""."""
    if not os.path.isdir(ws.path):
        return f"no checkout at {ws.path}"
    rc, git_dir = await git(ws, "rev-parse", "--absolute-git-dir")
    if rc:
        return f"not a git checkout: {git_dir.strip()}"
    for marker, what in (
        ("rebase-merge", "a rebase"),
        ("rebase-apply", "a rebase"),
        ("MERGE_HEAD", "a merge"),
        ("CHERRY_PICK_HEAD", "a cherry-pick"),
    ):
        if os.path.exists(os.path.join(git_dir.strip(), marker)):
            return f"{what} is in progress"
    rc, status = await git(ws, "status", "--porcelain", "--untracked-files=no")
    if rc:
        return f"git status failed: {status.strip()}"
    return "uncommitted changes" if status.strip() else ""


async def branch_off(ws: Workspace, local: str, branch: str) -> str:
    """Make @local from origin/@branch, unless that drops commits only @local has (an
    earlier pick not pushed yet, say): "", else why not."""
    rc, out = await git(ws, "fetch", "origin", branch)
    if rc:
        return f"git fetch failed: {_last_line(out)}"
    base = f"origin/{branch}"
    # by patch, not by commit: a pick merged under another SHA (rebased on submit) is on base
    rc, out = await git(
        ws, "rev-list", "--count", "--cherry-pick", "--right-only", f"{base}...refs/heads/{local}"
    )
    if not rc and out.strip() not in ("", "0"):  # rc: no such branch yet
        return (
            f"{local} has {out.strip()} commit(s) not on {base}; to start over:"
            f" git -C {shlex.quote(ws.path)} checkout --detach && git -C"
            f" {shlex.quote(ws.path)} branch -D {shlex.quote(local)}"
        )
    rc, out = await git(ws, "checkout", "-B", local, base)
    return f"git checkout failed: {_last_line(out)}" if rc else ""


# What Claude Code loads from a clone on its own (hooks run unasked) besides the code.
AGENT_FILES = {"CLAUDE.md", "CLAUDE.local.md", ".mcp.json"}


def select_agent_config_paths(changed: Sequence[str], named_in: str) -> list[str]:
    """The @changed paths Claude Code would load as its configuration: under .claude/,
    an AGENT_FILES name, or named in @named_in: the clone's settings and .mcp.json, and
    what its CLAUDE.md files import or link to."""
    return [
        path
        for path in changed
        if ".claude" in path.split("/") or os.path.basename(path) in AGENT_FILES or path in named_in
    ]


def extract_named_paths(path: str, text: str) -> str:
    """What of @path's @text can name a file Claude Code loads: of a CLAUDE.md only its
    @imports (prose names many paths; a symlink's blob is just its target), else all."""
    if path.endswith(".md") and re.search(r"\s", text.strip()):
        return " ".join(re.findall(r"(?:^|\s)@(\S+)", text))
    return text


async def detect_agent_config_change(ws: Workspace, branch: str) -> bool:
    """Whether the fetched change (FETCH_HEAD, with its unmerged parents) changes what
    Claude Code would load from the clone; True when git can't tell."""
    # -z: unquoted paths (git quotes non-ASCII ones); \n too: stderr comes along
    rc, out = await git(
        ws, "diff", "-z", "--no-renames", "--name-only", f"origin/{branch}...FETCH_HEAD"
    )
    if rc:
        return True
    named_in = ""
    # unchanged by the change unless flagged anyway, so these are the merged versions
    for path in (".claude/settings.json", ".mcp.json", "CLAUDE.md", ".claude/CLAUDE.md"):
        rc, text = await git(ws, "show", f"FETCH_HEAD:{path}")
        if not rc:
            named_in += f"{extract_named_paths(path, text)}\n"
    for path in (".claude/settings.local.json", "CLAUDE.local.md"):  # untracked: on disk
        full = os.path.join(ws.path, path)
        if os.path.islink(full):  # open() reads the target, not its name
            named_in += f"{os.readlink(full)}\n"
        try:
            with open(full) as f:
                named_in += f"{extract_named_paths(path, f.read())}\n"
        except OSError:
            pass
    changed = [path for path in re.split(r"[\0\n]", out) if path]
    return bool(select_agent_config_paths(changed, named_in))


def write_settings() -> None:
    """The Claude Code settings every workspace session gets with --settings: the hooks
    that report its state, and what it may not run."""
    command = shlex.join([sys.executable, "-I", HOOK_SCRIPT, WORKSPACE_STATE_DIR])
    hook = [{"hooks": [{"type": "command", "command": command}]}]
    settings = {
        "hooks": {
            "UserPromptSubmit": hook,
            "Notification": hook,
            "Stop": hook,
            "PostToolUse": [{"matcher": "*", **hook[0]}],
        },
        "permissions": {"deny": DENY},
    }
    os.makedirs(os.path.dirname(WORKSPACE_SETTINGS), exist_ok=True)
    with open(WORKSPACE_SETTINGS, "w") as f:
        json.dump(settings, f, indent=2)


def _last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


async def dispatch(
    ws: Workspace,
    ch: dict,
    task: str,
    *,
    me: str | None,
    pool: Sequence[dict] = (),
    target: str | None = None,
) -> str | None:
    """Check @ch out in @ws and start a Claude Code session on @task there (a backpick
    onto @target, picked from pick_source). None once it runs, else why not."""
    branch = target or ch.get("branch") or ""
    if ws.branch != branch:
        return f"{ws.name} is a {ws.branch} workspace, the change needs {branch}"
    if ws.name in PENDING:
        return f"{ws.name} is being set up for another change"
    PENDING.add(ws.name)  # before the first await: a second dispatch must see it
    try:
        return await _dispatch(ws, ch, task, me=me, pool=pool, branch=branch)
    finally:
        PENDING.discard(ws.name)


async def _dispatch(
    ws: Workspace, ch: dict, task: str, *, me: str | None, pool: Sequence[dict], branch: str
) -> str | None:
    alive = await windows()
    if alive is None:
        return "tmux is not installed or did not answer"
    if (job := ASSIGNED.get(ws.name)) and ws.name in alive:
        return f"{ws.name} is working on #{job.get('num')}"
    if why := await dirty(ws):
        return f"{ws.name}: {why}"
    source = pick_source(ch, branch, pool) if task == "backpick" else ch
    num, ps = int(source["number"]), cur_ps(source) or 1
    rc, out = await git(ws, "fetch", "origin", change_ref(num, ps))
    if rc:
        return f"{ws.name}: git fetch failed: {_last_line(out)}"
    jobs = [name for name, job in ci_jobs(ch).items() if job.get("state") == "fail"]
    fields = {
        "url": gerrit_url(int(ch["number"]), ch.get("project")),
        "num": ch["number"],
        "ps": cur_ps(ch) or "",
        "branch": branch,
        "subject": ch.get("subject", ""),
        "jobs": ", ".join(jobs) or "none reported",
    }
    restricted = False
    if task == "backpick":
        rc, sha = await git(ws, "rev-parse", "FETCH_HEAD")
        local = pick_branch(ch, branch, me)
        why = await branch_off(ws, local, branch)
        fields |= {
            "source_url": gerrit_url(num, source.get("project")),
            "source_branch": source.get("branch", ""),
            "sha": sha.strip(),
            "local_branch": local,
        }
    else:
        # someone else's change could bring hooks that would run unasked in this
        # already trusted clone: then only the user's own settings
        restricted = not is_mine(ch, me) and await detect_agent_config_change(ws, branch)
        rc, out = await git(ws, "checkout", "--detach", "FETCH_HEAD")
        why = f"git checkout failed: {_last_line(out)}" if rc else ""
    if why:
        return f"{ws.name}: {why}"
    write_settings()
    argv = [
        "env",
        f"GMINE_WS={ws.name}",
        *shlex.split(WORKSPACE_CLAUDE),
        *(["--setting-sources", "user"] if restricted else []),
        "--settings",
        WORKSPACE_SETTINGS,
        # without a task the limits go to the system prompt, below whatever you type
        *(
            ["--append-system-prompt", LIMITS.strip()]
            if task == "prompt"
            else [prompt(task, fields)]
        ),
    ]
    clear_hook(ws.name)
    rc, out = await start_window(ws, argv)
    if rc:
        return f"{ws.name}: tmux failed: {_last_line(out)}"
    ASSIGNED[ws.name] = {
        "num": int(ch["number"]),
        "ps": cur_ps(ch),
        "task": task,
        "branch": branch,
        "subject": ch.get("subject", ""),
        "started": time.time(),
    }
    save_assignments()
    LIVE[ws.name] = state_of(ws.name)
    return None
