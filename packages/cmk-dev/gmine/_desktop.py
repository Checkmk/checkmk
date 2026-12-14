# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"
# mypy: disable-error-code="unreachable"

"""The desktop around gmine: icon, windows, link routing (app router extension, Chrome's debugging port), notifications, dock badge, launchers."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import time
import webbrowser
from importlib.resources import files
from typing import TYPE_CHECKING

from ._config import (
    CDP_PORT,
    CFG,
    CONFIG_FILE,
    DESKTOP_ID,
    FAKE,
    NOTIFY,
    NOTIFY_TIMEOUT,
    NOTIFY_URGENCY,
    ROUTES,
    TERMINAL_FONT,
    WINDOW_TITLE,
)
from ._net import in_background, NET
from ._netlog import netlog
from ._state import LAYOUT, save_layout

if TYPE_CHECKING:
    import socket
    from collections.abc import Iterable, Sequence
    from importlib.resources.abc import Traversable

    from aiohttp import ClientWebSocketResponse


def resource(name: str) -> Traversable:
    """A file shipped next to gmine's code (gmine/resources): the icon, and the
    scripts the desktop integration writes out."""
    return files("gmine").joinpath("resources", name)


def _ensure_icon(path: str) -> str:
    """The gmine icon (resources/gmine.png), copied next to the config file on first
    use; notify_icon in the config overrides it with any custom image."""
    if not os.path.exists(path):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(resource("gmine.png").read_bytes())
        except Exception:
            pass
    return path


if CFG.get("notify_icon"):
    _NOTIFY_ICON = os.path.expanduser(str(CFG["notify_icon"]))
else:  # default: materialize the embedded icon next to the config
    _NOTIFY_ICON = _ensure_icon(os.path.join(os.path.dirname(CONFIG_FILE), "gmine.png"))
_RAISE_CMD = (
    "gdbus call --session --dest org.gnome.Shell "
    "--object-path /de/lucaswerkmeister/ActivateWindowByTitle "
    "--method de.lucaswerkmeister.ActivateWindowByTitle.activateByTitle"
)


FOCUS_FILE = os.path.expanduser("~/.cache/gmine/focus")  # click target — gmine polls it
APP_DIRS = [os.path.expanduser("~/.local/share/applications")] + [
    os.path.join(d, "applications")
    for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
    if d
]


def desktop_entry(path: str) -> dict:
    """Parse a .desktop file's [Desktop Entry] section into a plain dict."""
    out: dict[str, str] = {}
    try:
        with open(path) as f:
            section = ""
            for raw in f:
                line = raw.strip()
                if line.startswith("["):
                    section = line
                elif "=" in line and section == "[Desktop Entry]" and not line.startswith("#"):
                    k, _, v = line.partition("=")
                    out.setdefault(k.strip(), v.strip())
    except OSError:
        pass
    return out


def find_desktop(ident: str) -> str | None:
    """Path of an installed .desktop, by desktop id or by Chrome app id.

    Chrome installs a PWA as `chrome-<app id>-<profile>.desktop`, so the 32-char
    app id (what the user sees in chrome://apps and in --list-apps) is enough —
    no need to know which profile installed it."""
    names = [ident, f"{ident}.desktop"] if ident.endswith(".desktop") else [f"{ident}.desktop"]
    for d in APP_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return p
        try:  # chrome-<app id>-Profile_N.desktop
            hit = sorted(n for n in os.listdir(d) if n.startswith(f"chrome-{ident}-"))
        except OSError:
            continue
        if hit:
            return os.path.join(d, hit[0])
    return None


def desktop_command(path: str, url: str) -> list[str]:
    """A .desktop's Exec as an argv, field codes resolved for `url`.

    An entry without %u gets the URL appended. Chrome's PWA entries are such
    entries, but Chrome ignores that URL next to --app-id, so `route_command`
    hands it over as --app-launch-url-for-shortcuts-menu-item instead."""
    exec_line = desktop_entry(path).get("Exec", "")
    if not exec_line:
        return []
    argv, placed = [], False
    for tok in shlex.split(exec_line):
        if tok in ("%u", "%U", "%f", "%F"):
            argv.append(url)
            placed = True
        elif tok.startswith("%"):  # %i %c %k … — nothing useful to pass
            continue
        else:
            argv.append(tok)
    if not placed:
        argv.append(url)
    return argv


def _activate(method: str, value: str) -> bool:
    """One call of the ActivateWindowByTitle shell extension: True when it raised a window.
    Raises when gdbus is missing or the shell doesn't answer in time."""
    out = subprocess.run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Shell",
            "--object-path",
            "/de/lucaswerkmeister/ActivateWindowByTitle",
            "--method",
            f"de.lucaswerkmeister.ActivateWindowByTitle.{method}",
            value,
        ],
        capture_output=True,
        text=True,
        timeout=5,
        stdin=subprocess.DEVNULL,
        check=False,
    ).stdout
    return "true" in out


def raise_window(candidates: Iterable[str], titles: Iterable[str] = ()) -> bool:
    """Focus an already-open window: by WM class, trying each candidate in turn, then by
    exact title for the terminals that can set a title but no class.

    True means one existed and was raised. Chrome PWAs need candidates because the
    class differs per session type: on Wayland it's the .desktop basename
    (`chrome-<app id>-Profile_N`), on X11 the StartupWMClass (`crx_<app id>`)."""
    if isinstance(candidates, str):
        candidates = [candidates]
    if isinstance(titles, str):
        titles = [titles]
    try:
        return any(_activate("activateByWmClass", c) for c in candidates if c) or any(
            _activate("activateByTitle", t) for t in titles if t
        )
    except Exception:  # no gdbus, or a shell that doesn't answer: asking again waits again
        return False


def route_for(url: str) -> dict | None:
    """The first [[routes]] entry matching `url` (substring, or regex = true)."""
    for r in ROUTES:
        pat = str(r.get("match", ""))
        if not pat:
            continue
        try:
            hit = bool(re.search(pat, url)) if r.get("regex") else pat in url
        except re.error:  # a broken pattern must not break opening links
            hit = False
        if hit:
            return r
    return None


def route_command(route: dict, url: str) -> tuple[list[str], list[str]]:
    """(argv, wm-class candidates) for a route — `exec` wins, then `app_id`/`desktop`."""
    explicit = [str(route["wmclass"])] if route.get("wmclass") else []
    if route.get("exec"):
        argv = [url if t in ("%u", "%U", "{url}") else t for t in shlex.split(str(route["exec"]))]
        if url not in argv:
            argv.append(url)
        return argv, explicit
    ident = str(route.get("app_id") or route.get("desktop") or "")
    if not ident:
        return [], explicit
    path = find_desktop(ident)
    if not path:
        return [], explicit
    base = os.path.basename(path)[: -len(".desktop")]
    classes = [*explicit, base, desktop_entry(path).get("StartupWMClass", "")]
    if route.get("app_id"):
        classes.append(f"crx_{route['app_id']}")  # X11 name for a Chrome PWA
    argv = desktop_command(path, url)
    if any(t.startswith("--app-id=") for t in argv) and not route.get("capture"):
        argv = [t for t in argv if t != url]
        argv.append(f"--app-launch-url-for-shortcuts-menu-item={url}")
    if route.get("capture"):
        # `chrome --app-id=<id> <url>` always opens a NEW app window — Chrome has no
        # command line for "navigate the window you already have". Dropping --app-id
        # hands the URL to Chrome itself in that profile, which routes it into the
        # already-open app window *if* the app has "Open supported links in this app"
        # enabled (chrome://apps). Without that setting it lands as a browser tab.
        argv = [t for t in argv if not t.startswith("--app-id=")]
    return argv, list(dict.fromkeys(c for c in classes if c))


ROUTER_SOCK = os.path.expanduser("~/.cache/gmine/route.sock")  # gmine -> extension bridge


async def router_navigate(url: str, scope: str, seconds: float = 2.0) -> bool:
    """Ask the browser extension to point an already-open app window at `url`.

    Chrome's command line can only ever *launch* (a new window); navigating a window
    that already exists needs to happen from inside the browser. `--install-app-router`
    sets up a small extension plus a native-messaging host that listens on
    ROUTER_SOCK; this is the client end. False = not installed, not running, or no
    matching app window — the caller then falls back to launching."""
    if not os.path.exists(ROUTER_SOCK):
        return False
    try:
        async with asyncio.timeout(seconds):
            reader, writer = await asyncio.open_unix_connection(ROUTER_SOCK)
            try:
                writer.write(json.dumps({"url": url, "scope": scope}).encode() + b"\n")
                await writer.drain()
                reply = json.loads((await reader.read(4096)).decode() or "{}")
            finally:
                writer.close()
    except Exception:
        return False
    ok = bool(reply.get("ok"))
    netlog(
        "route",
        url,
        note="navigated existing window" if ok else f"router: {reply.get('reason', 'no window')}",
    )
    return ok


# astrein: disable=unused-private-name
def _ws_recv(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


async def cdp_targets(port: int) -> list:
    """Chrome's open pages, via the debugging port's plain-HTTP target list."""
    try:
        return json.loads(await NET.fetch_text(f"http://127.0.0.1:{port}/json", seconds=1.5))
    except Exception:
        return []


# a browser tab reports display-mode "browser"; an installed app's window doesn't
_IN_APP_WINDOW = "!matchMedia('(display-mode: browser)').matches"


async def _cdp_call(
    ws: ClientWebSocketResponse, msg_id: int, method: str, params: dict | None = None
) -> dict:
    """Send one CDP command and return its reply (events arrive interleaved)."""
    await ws.send_json({"id": msg_id, "method": method, "params": params or {}})
    for _ in range(8):
        msg = await ws.receive_json()
        if msg.get("id") == msg_id:
            return msg
    return {"error": {"message": "no reply"}}


async def cdp_navigate(url: str, scope: str, port: int) -> bool:
    """Point the already-open *app window* whose URL is in `scope` at `url`, via CDP.

    /json lists browser tabs and app windows alike, so a plain tab on the same site
    must not win just by coming first — each candidate is asked for its display mode,
    like the extension's `windowType: "app"` query."""
    if not port:
        return False
    pages = [
        t
        for t in await cdp_targets(port)
        if t.get("type") == "page"
        and (t.get("url") or "").startswith(scope)
        and t.get("webSocketDebuggerUrl")
    ]
    for page in pages:
        try:
            async with asyncio.timeout(4):
                # no Origin header: Chrome rejects cross-origin debugger handshakes
                async with (await NET.http()).ws_connect(
                    page["webSocketDebuggerUrl"], origin=None, autoping=False
                ) as ws:
                    probe = await _cdp_call(
                        ws,
                        1,
                        "Runtime.evaluate",
                        {"expression": _IN_APP_WINDOW, "returnByValue": True},
                    )
                    if probe.get("result", {}).get("result", {}).get("value") is not True:
                        continue  # a browser tab on the same site, not the app
                    msg = await _cdp_call(ws, 2, "Page.navigate", {"url": url})
                    ok = "error" not in msg
                    if ok:
                        await _cdp_call(ws, 3, "Page.bringToFront")
                    netlog(
                        "route",
                        url,
                        note="cdp navigated existing window"
                        if ok
                        else f"cdp: {msg['error'].get('message', '?')}",
                    )
                    return ok
        except Exception as exc:  # a closed or hung page: try the next one
            netlog("route", url, note=f"cdp: {type(exc).__name__}")
    return False


def route_scope(route: dict, url: str) -> str:
    """URL prefix identifying the app's window — the route's `scope`, else the origin."""
    if route.get("scope"):
        return str(route["scope"])
    m = re.match(r"(https?://[^/]+)", url)
    return f"{m.group(1)}/" if m else url


async def route_open(url: str) -> bool:
    """Open `url` in the app its route names. False = no route (or a broken one),
    so the caller falls back to the normal browser.

    Preferred path is the browser extension (`--install-app-router`), which navigates
    the app window you already have. Without it — or with no such window open — the
    app is launched instead, after focusing any existing window so the link doesn't
    land behind it."""
    route = route_for(url)
    if route is None:
        return False
    if route.get("navigate", True):  # reuse the window that is already open:
        scope = route_scope(route, url)  # extension first, CDP if it isn't loaded
        if await router_navigate(url, scope):
            return True
        if await cdp_navigate(url, scope, int(route.get("cdp_port", CDP_PORT) or 0)):
            return True
    argv, classes = route_command(route, url)
    if not argv:
        return False
    await asyncio.to_thread(raise_window, classes)  # gdbus, up to its timeout
    try:
        subprocess.Popen(
            argv,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return False
    return True


def open_url(url: str) -> None:
    """Open a URL: its routed app if one matches, else the real browser (bypassing
    the gmine URL-router shim, so gmine's own links don't bounce back into gmine).
    Routing may ask Chrome's debugging port, so it runs in the background: a key
    press returns at once."""
    if url:
        in_background(aopen_url(url))


async def aopen_url(url: str) -> None:
    if await route_open(url):
        return
    os.environ["GMINE_NO_INTERCEPT"] = "1"  # the router shim checks this and passes through
    try:
        webbrowser.open(url)
    finally:
        os.environ.pop("GMINE_NO_INTERCEPT", None)


class Babysat:
    """The branches an otter `gerrit-babysit-*` workflow is currently watching.

    A red job on one of those changes is not the user's to chase: the babysitter
    rebases it, reruns the flaky jobs, hands the real failures to an agent and only
    writes when it is out of moves — so a CI popup here would be the same event a
    second time. Its own changes on any other branch have nobody watching them and
    keep notifying.

    Derived from `otter status` (13 ms) rather than configured, so the answer follows
    reality: install the 2.5.0 babysitter and 2.5.0 goes quiet, stop one and its
    alerts come straight back. An absent otter, a dormant workflow or a failing call
    all mean "nothing is babysat", which is the behaviour gmine had before.
    """

    TTL = 300
    ROW = re.compile(r"^gerrit-babysit-(?P<branch>[\w.-]+?)(?:@\S+)?\s+\S+\s+(?P<state>\w+)")

    def __init__(self) -> None:
        self._branches: set[str] = set()
        self._read_at = 0.0

    async def branches(self) -> set[str]:
        if self._branches and time.time() - self._read_at < self.TTL:
            return self._branches
        self._read_at = time.time()
        self._branches = await self._read()
        return self._branches

    @classmethod
    async def _read(cls) -> set[str]:
        if FAKE or (status := await otter("status")) is None:
            return set()
        return {
            cls.branch(match.group("branch"))
            for line in status[1].splitlines()
            if (match := cls.ROW.match(line.strip())) and match.group("state").lower() == "running"
        }

    @staticmethod
    def branch(suffix: str) -> str:
        """`gerrit-babysit-2-5-0` watches `2.5.0`: a workflow name cannot hold a dot."""
        return suffix.replace("-", ".") if suffix[:1].isdigit() else suffix


BABYSAT = Babysat()


async def otter(*argv: str, seconds: float = 5) -> tuple[int, str] | None:
    """Run `otter <argv>`: (exit code, stdout and stderr), or None when otter is not
    installed or does not answer within @seconds."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "otter",
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(seconds):
            stdout, _ = await proc.communicate()
    except TimeoutError:
        return None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    return proc.returncode or 0, stdout.decode(errors="replace")


RUN_ROW = re.compile(
    r"^(?P<id>[0-9a-f-]{36})\s+\S+ \S+\s+(?P<status>\w+)\s+(?P<workflow>\S+)\s*(?P<trigger>\S*)"
)


async def running_runs(workflow: str) -> list[tuple[str, str]] | None:
    """[(run id, trigger)] of @workflow's runs that are running right now, from
    `otter run list`; None when otter can't tell."""
    if FAKE:
        return []
    listed = await otter("run", "list", "--workflow", workflow)
    if listed is None or listed[0] != 0:
        return None
    return [
        (match["id"], match["trigger"])
        for line in listed[1].splitlines()
        if (match := RUN_ROW.match(line.strip()))
        and match["status"] == "running"
        and match["workflow"] == workflow
    ]


async def stop_run(run_id: str) -> str | None:
    """`otter run stop`: None once the run's processes are gone, else why not."""
    stopped = await otter("run", "stop", run_id, seconds=30)
    if stopped is None:
        return "otter is not installed or did not answer"
    return None if stopped[0] == 0 else stopped[1].strip() or f"exit code {stopped[0]}"


def desktop_notify(
    title: str, body: str = "", urgency: str = "normal", num: int | str | None = None
) -> None:
    """Fire a libnotify desktop notification (best-effort, never waits). Clicking it
    raises the gmine window and (if num given) tells gmine to focus that change."""
    if not NOTIFY or FAKE:
        return
    # modest by default: normal urgency means the on-screen banner fades after a few
    # seconds but the notification stays in the notification list (critical would pin
    # the banner). We don't force an expire-timeout — a strict server treats that as
    # "close + drop from the list". Trailing space in the app-name dodges GNOME's
    # prefix-match against the live "gmine-tui" window (still displays as "gmine").
    # The caller's urgency wins, and NOTIFY_URGENCY is the floor: a config that asks for
    # "critical" pins everything, but an event gmine itself called critical (CI red, your
    # attention, an armed watch firing) must pin even under the default "normal". This
    # argument used to be accepted and dropped, so the priority tier only ever changed
    # *timing* — a CI failure still got the same fading banner as a new CC.
    rank = {"low": 0, "normal": 1, "critical": 2}
    level = max(rank.get(urgency, 1), rank.get(NOTIFY_URGENCY, 1))
    args = [
        "notify-send",
        "-a",
        "gmine ",
        "-u",
        {0: "low", 1: "normal", 2: "critical"}[level],
        "-A",
        "default=Open gmine",
    ]
    if NOTIFY_TIMEOUT > 0:
        args += ["-t", str(NOTIFY_TIMEOUT)]
    if os.path.exists(_NOTIFY_ICON):
        args += ["-i", _NOTIFY_ICON]
    args += [title, body]
    # detached shell: notify-send -A blocks until clicked/dismissed, then (only on click)
    # writes the change id for gmine to pick up + raises the window. Fire-and-forget.
    quoted = " ".join(shlex.quote(a) for a in args)
    # num is a change number, or the literal "log" — the catch-up rollup summarises
    # several changes, so it opens the event log rather than picking one of them
    target = ""
    if num is not None:
        try:
            target = str(int(num))
        except TypeError, ValueError:
            target = str(num)
    focus = f"echo {shlex.quote(target)} > {shlex.quote(FOCUS_FILE)}; " if target else ""
    script = (
        f'a=$({quoted}); [ "$a" = default ] && '
        f"{{ {focus}{_RAISE_CMD} {shlex.quote(WINDOW_TITLE)}; }}"
    )
    try:
        subprocess.Popen(
            ["sh", "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


# The dock badge's process: resources/badge_helper.py.in, a persistent
# Unity-LauncherEntry helper. The Ubuntu dock clears the count badge when the emitting
# D-Bus connection disconnects, so a long-lived process must hold it. Runs under the
# system python (which has the GObject bindings); fed counts via stdin.
_BADGE_PROC = None


def set_badge(count: int) -> None:
    """Set/clear the gmine dock-icon count badge (Unity LauncherEntry), via a
    persistent helper so the badge survives (a transient emit gets cleared)."""
    global _BADGE_PROC
    if FAKE:
        return
    try:
        if _BADGE_PROC is None or _BADGE_PROC.poll() is not None:
            _BADGE_PROC = subprocess.Popen(
                [
                    "/usr/bin/python3",
                    "-c",
                    resource("badge_helper.py.in").read_text(),
                    f"application://{DESKTOP_ID}",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        if _BADGE_PROC.stdin is not None:  # always: it is started with a pipe
            _BADGE_PROC.stdin.write(f"{count}\n")
            _BADGE_PROC.stdin.flush()
    except Exception:
        pass


ROUTER_DIR = os.path.expanduser("~/.local/share/gmine/app-router")
ROUTER_HOST_NAME = "com.gmine.router"


def chrome_extension_id(pubkey_der: bytes) -> str:
    """Chrome derives an unpacked extension's id from its public key: the first 16
    bytes of sha256(DER), hex, digits mapped 0-f -> a-p. Pinning the key in the
    manifest means the id is known before the extension is ever loaded — so the
    native-messaging manifest can name it up front."""
    import hashlib

    digest = hashlib.sha256(pubkey_der).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def install_app_router() -> None:
    """Generate the routing extension + native host so [[routes]] can navigate an
    app window that is already open instead of launching another one."""
    import base64

    os.makedirs(ROUTER_DIR, exist_ok=True)
    key = os.path.join(ROUTER_DIR, "key.pem")
    if not os.path.exists(key):
        with open(key, "wb") as f:
            f.write(
                subprocess.run(
                    ["openssl", "genrsa", "2048"], capture_output=True, check=True
                ).stdout
            )
        os.chmod(key, 0o600)
    der = subprocess.run(
        ["openssl", "rsa", "-in", key, "-pubout", "-outform", "DER"],
        capture_output=True,
        check=True,
    ).stdout
    ext_id = chrome_extension_id(der)

    with open(os.path.join(ROUTER_DIR, "manifest.json"), "w") as f:
        json.dump(
            {
                "manifest_version": 3,
                "name": "gmine app router",
                "version": "1.0",
                "description": "Points an already-open Chrome app window at a link "
                "routed by gmine.",
                "key": base64.b64encode(der).decode(),
                "permissions": ["tabs", "nativeMessaging"],
                "background": {"service_worker": "background.js"},
            },
            f,
            indent=2,
        )
    with open(os.path.join(ROUTER_DIR, "background.js"), "w") as f:
        f.write(resource("router_background.js.in").read_text() % {"host": ROUTER_HOST_NAME})
    host = os.path.join(ROUTER_DIR, "route-host")
    with open(host, "w") as f:
        sock = ROUTER_SOCK.replace(os.path.expanduser("~"), "~")
        f.write(resource("router_host.py.in").read_text() % {"sock": sock})
    os.chmod(host, 0o755)  # noqa: S103  # an executable

    wrote = []
    for base in ("~/.config/google-chrome", "~/.config/chromium", "~/.config/google-chrome-beta"):
        d = os.path.expanduser(os.path.join(base, "NativeMessagingHosts"))
        if not os.path.isdir(os.path.dirname(d)):
            continue
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{ROUTER_HOST_NAME}.json"), "w") as f:
            json.dump(
                {
                    "name": ROUTER_HOST_NAME,
                    "description": "gmine app router",
                    "path": host,
                    "type": "stdio",
                    "allowed_origins": [f"chrome-extension://{ext_id}/"],
                },
                f,
                indent=2,
            )
        wrote.append(os.path.join(d, f"{ROUTER_HOST_NAME}.json"))

    print(f"extension:   {ROUTER_DIR}")
    for w in wrote:
        print(f"native host: {w}")
    print(f"extension id: {ext_id}  (pinned by the key — stable across reloads)")
    print()
    print("load it once:")
    print("  1. chrome://extensions  ->  enable Developer mode")
    print(f"  2. 'Load unpacked'  ->  {ROUTER_DIR}")
    print("  3. reload it after this command if it was already loaded")
    print()
    print("then routed links navigate the app window you already have; gmine falls")
    print("back to launching the app when it isn't running. `navigate = false` on a")
    print("route opts out.")


_CDP_MANAGED_FLAGS = re.compile(r"\s+--(?:remote-debugging-port|user-data-dir)=\S+")


def _desktop_with_flags(src: str, dst: str, flags: list) -> bool:
    """Write `src` to `dst` with `flags` on every Exec line. False = nothing changed.

    Any flag this function manages is stripped first, so re-running with a different
    port or data dir replaces the old one instead of stacking a second copy."""
    out, changed = [], False
    joined = " ".join(flags)
    with open(src) as f:
        for line in f:
            if line.startswith("Exec="):
                stripped = _CDP_MANAGED_FLAGS.sub("", line.rstrip("\n"))
                head, _, rest = stripped.partition(" ")  # after the binary, before %U
                new = f"{head} {joined} {rest}".rstrip() if rest else f"{head} {joined}"
                changed = changed or new != line.rstrip("\n")
                out.append(new + "\n")
            else:
                out.append(line)
    if not changed and src == dst:
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "w") as f:
        f.writelines(out)
    return changed


def patch_chrome_launchers(flags: list, quiet: bool = False) -> str:
    """Put `flags` on every entry that can start Chrome — the browser launcher (copied
    into ~/.local/share/applications), the autostart entries, and the installed apps.

    Chrome is a singleton: whichever of them starts first fixes the flags for every
    window that follows, so clicking the GitHub app on a cold desktop has to set them
    up just as much as the browser icon does. Originals are kept as .gmine-bak."""
    import glob
    import shutil

    src = next(
        (
            p
            for p in (os.path.join(d, "google-chrome.desktop") for d in APP_DIRS[1:])
            if os.path.exists(p)
        ),
        None,
    )
    if src is None:
        print("google-chrome.desktop not found in", APP_DIRS[1:])
        raise SystemExit(1)
    dst = os.path.expanduser("~/.local/share/applications/google-chrome.desktop")
    _desktop_with_flags(src, dst, flags)
    if not quiet:
        print(f"launcher:  {dst}")
    for pat, label in (
        ("~/.config/autostart/chrome*.desktop", "autostart"),
        ("~/.local/share/applications/chrome-*.desktop", "app"),
    ):
        for p in sorted(glob.glob(os.path.expanduser(pat))):
            if not os.path.exists(p + ".gmine-bak"):  # keep the original once, for undo
                shutil.copy2(p, p + ".gmine-bak")
            if _desktop_with_flags(p, p, flags) and not quiet:
                print(f"{label}: {p}")
    desktop_tool(["update-desktop-database", os.path.dirname(dst)])
    return dst


def _chrome_running() -> bool:
    return (
        subprocess.run(
            ["pgrep", "-f", "/opt/google/chrome/chrome "],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def install_cdp_launcher(port: int = 9222) -> None:
    """Add --remote-debugging-port to how Chrome starts, so the CDP route mode has a
    port to talk to. See install_cdp_profile for why that alone isn't enough."""
    patch_chrome_launchers([f"--remote-debugging-port={port}"])
    print()
    print("⚠  while Chrome runs with this port open, ANY process on this machine can")
    print("   drive the browser through it — read cookies, open pages, act as you.")
    print("   Undo: delete the launcher copy above and restore the .gmine-bak files.")
    print()
    print("Chrome is a singleton, so the flag only takes hold on a COLD start:")
    print("  1. quit Chrome entirely (every window, including app windows)")
    print("  2. pgrep -af 'google-chrome|/opt/google/chrome/chrome ' must be empty")
    print("  3. start it from the launcher")
    print(f"  4. curl -s http://127.0.0.1:{port}/json/version   should answer")
    print(f"then set cdp_port = {port} in ~/.config/gmine.toml")
    print()
    print("If step 4 stays silent, Chrome is refusing the port because the profile is")
    print("in the default directory (Chrome 136+): `gmine --install-cdp-profile` moves")
    print("it out of the way, apps and logins included.")


CHROME_DATA_DIR = os.path.expanduser("~/.config/google-chrome")


def install_cdp_profile(target: str = "~/.config/google-chrome-cdp", port: int = 9222) -> None:
    """Relocate Chrome's user data so DevTools debugging is allowed at all.

    Chrome 136+ ignores --remote-debugging-port whenever the profile lives in the
    default user data dir ("DevTools remote debugging requires a non-default data
    directory") — a cookie-theft mitigation. Starting Chrome with a fresh
    --user-data-dir satisfies it but throws away every login and installed app.

    Moving the existing directory keeps all of that: profiles, cookies, installed
    PWAs, extensions and history are files inside it, so a rename carries them over
    whole. Nothing is copied and nothing is deleted, and the launchers are pointed at
    the new path in the same pass — otherwise a launch without the flag would quietly
    start a blank profile at the old location."""
    dst = os.path.expanduser(target)
    if _chrome_running():
        print("Chrome is still running — quit every window (app windows too) first.")
        raise SystemExit(1)
    if os.path.exists(dst) and os.path.exists(CHROME_DATA_DIR):
        print(f"both {CHROME_DATA_DIR} and {dst} exist — refusing to merge two profiles.")
        print("Remove or rename whichever one you don't want, then re-run.")
        raise SystemExit(1)
    if not os.path.exists(dst):
        if not os.path.isdir(CHROME_DATA_DIR):
            print(f"{CHROME_DATA_DIR} not found — nothing to move.")
            raise SystemExit(1)
        os.rename(CHROME_DATA_DIR, dst)  # same filesystem: instant, nothing copied
        print(f"moved {CHROME_DATA_DIR}  ->  {dst}")
    else:
        print(f"already relocated: {dst}")
    patch_chrome_launchers([f"--user-data-dir={dst}", f"--remote-debugging-port={port}"])
    print()
    print("⚠  while Chrome runs with this port open, ANY process on this machine can")
    print("   drive the browser through it — read cookies, open pages, act as you.")
    print()
    print("start Chrome from the launcher (not from a shell — a bare `google-chrome`")
    print("has no --user-data-dir and would open an empty profile), then:")
    print(f"  curl -s http://127.0.0.1:{port}/json/version   should answer")
    print()
    print("undo: quit Chrome, restore the *.gmine-bak launchers, delete")
    print("      ~/.local/share/applications/google-chrome.desktop, then")
    print(f"      mv {dst} {CHROME_DATA_DIR}")


def list_apps() -> str:
    """Installed apps with the id to put in a [[routes]] entry — Chrome PWAs first
    (their 32-char app id is what `app_id =` wants), then everything else."""
    apps, seen = [], set()
    for d in APP_DIRS:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if not n.endswith(".desktop") or n in seen:
                continue
            seen.add(n)
            e = desktop_entry(os.path.join(d, n))
            if e.get("NoDisplay", "").lower() == "true" or not e.get("Name"):
                continue
            m = re.match(r"chrome-([a-p]{32})-", n)
            apps.append(
                (
                    0 if m else 1,
                    e["Name"],
                    m.group(1) if m else n[: -len(".desktop")],
                    e.get("StartupWMClass", ""),
                )
            )
    out = [f"{'app_id / desktop id':<40} {'name':<28} wm class", "-" * 90]
    for _, name, ident, wmclass in sorted(apps):
        out.append(f"{ident:<40} {name:<28} {wmclass}")
    out += [
        "",
        "route a URL to one of these:",
        "",
        "  [[routes]]",
        '  match = "github.com"',
        '  app_id = "<id from the first column>"',
    ]
    return "\n".join(out)


def desktop_tool(argv: list[str]) -> bool:
    """Run an optional desktop helper (update-desktop-database, xdg-settings, ...);
    False when it is not installed — a minimal system or container has none of them."""
    try:
        return subprocess.run(argv, capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def gmine_cmd(warn: bool = False) -> list[str]:
    """The command that starts this gmine again, for the launchers it writes: the
    installed `gmine` on $PATH (pipx / uv tool keep that path across upgrades), else
    the entry point it was started through, else this file on the current interpreter
    (a checkout). With `warn`, say when that path may not last: `uvx` runs gmine from
    a throw-away environment in uv's cache, and a launcher pointing there breaks once
    the cache is cleaned."""
    import shutil

    if installed := shutil.which("gmine"):
        return [installed]
    if os.path.basename(sys.argv[0]) == "gmine" and os.access(sys.argv[0], os.X_OK):
        cmd = [os.path.abspath(sys.argv[0])]
    else:
        cmd = [sys.executable, "-m", "gmine"]
    if warn:
        print(
            f"warning: gmine is not installed, so the launcher runs {shlex.join(cmd)},\n"
            "         which can disappear (with uvx: when uv cleans its cache).\n"
            "         Install it first: uv tool install packages/cmk-dev/gmine"
        )
    return cmd


def install_url_handler() -> None:
    """Make gmine the default browser via a router that sends Gerrit change links to
    gmine and everything else to Chrome (same window)."""

    shim = os.path.expanduser("~/.local/share/gmine/gerrit-open")
    desktop_id = "gmine-url.desktop"
    desk = os.path.expanduser(f"~/.local/share/applications/{desktop_id}")
    try:
        prev = subprocess.run(
            ["xdg-settings", "get", "default-web-browser"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
    except OSError:  # no xdg-utils
        prev = ""
    if prev and prev != desktop_id:  # remember the real browser for --uninstall + fallback
        try:
            with open(os.path.expanduser("~/.cache/gmine/prev-browser"), "w") as f:
                f.write(prev)
        except Exception:
            pass
    wmclass = str(CFG.get("browser_wmclass", "google-chrome"))  # for window focus
    prevfile = os.path.expanduser("~/.cache/gmine/prev-browser")
    os.makedirs(os.path.dirname(shim), exist_ok=True)
    with open(shim, "w") as f:
        f.write(f"""#!/bin/sh
# gmine Gerrit-link router (generated by `gmine --install-url-handler`).
# Gerrit *change* links -> gmine; everything else -> the previous default browser,
# launched via its .desktop (so it reuses the existing window as a TAB, not a bare
# exec that Chrome treats as a new launch) + focus that window.
url="$1"
prev=$(cat {prevfile} 2>/dev/null || echo google-chrome.desktop); prev=${{prev%.desktop}}
raise='gdbus call --session --dest org.gnome.Shell --object-path /de/lucaswerkmeister/ActivateWindowByTitle --method de.lucaswerkmeister.ActivateWindowByTitle.activateByWmClass'
browse() {{
    gtk-launch "$prev" "$@" >/dev/null 2>&1
    $raise {shlex.quote(wmclass)} >/dev/null 2>&1
    exit 0
}}
# links opened by gmine itself pass straight through to the browser (no re-routing)
[ -n "$GMINE_NO_INTERCEPT" ] && browse "$@"
if [ -n "$url" ] && {shlex.join(gmine_cmd(warn=True))} --open "$url" 2>/dev/null; then
    exit 0
fi
browse "$@"
""")
    os.chmod(shim, 0o755)  # noqa: S103  # an executable
    os.makedirs(os.path.dirname(desk), exist_ok=True)
    with open(desk, "w") as f:
        f.write(f"""[Desktop Entry]
Type=Application
Name=gmine Gerrit router
GenericName=Web Browser
Comment=Open Gerrit change links in gmine, everything else in the browser
Exec={shim} %u
Terminal=false
Categories=Network;WebBrowser;
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;text/xml;application/xhtml+xml;
""")
    desktop_tool(["update-desktop-database", os.path.dirname(desk)])
    if not desktop_tool(["xdg-settings", "set", "default-web-browser", desktop_id]):
        print("warning: xdg-settings failed or is missing (xdg-utils); set the default")
        print(f"         browser to {desktop_id} by hand")
    for mt in ("x-scheme-handler/http", "x-scheme-handler/https", "text/html"):
        desktop_tool(["xdg-mime", "default", desktop_id, mt])
    print(f"installed {shim}")
    print(f"installed {desk}")
    print(f"default web browser -> {desktop_id}  (was: {prev or 'unknown'})")
    print("Gerrit change links now open in gmine; other links -> previous default browser.")
    print("undo:  gmine --uninstall-url-handler")


def uninstall_url_handler() -> None:
    prev = "google-chrome.desktop"
    try:
        with open(os.path.expanduser("~/.cache/gmine/prev-browser")) as f:
            prev = f.read().strip() or prev
    except Exception:
        pass
    desktop_tool(["xdg-settings", "set", "default-web-browser", prev])
    for mt in ("x-scheme-handler/http", "x-scheme-handler/https", "text/html"):
        desktop_tool(["xdg-mime", "default", prev, mt])
    print(f"default web browser restored -> {prev}")


# after gmine exits, the window stays until Enter. Drain typeahead first: a key already
# in flight (you were voting) used to answer the prompt instantly and close the window
# on the traceback
_HOLD = (
    "{ echo; echo gmine exited - see ~/.cache/gmine/crash.log; "
    "read -t 0.5 -s -n 100000 _; echo press Enter to close; read -r _; }"
)
FONT_SIZE_ENV = "GMINE_FONT_SIZE"  # the size `--window` started foot with


def configured_size() -> float:
    """The size terminal_font names for its first font; foot's default without one."""
    size = re.search(r":size=([\d.]+)", TERMINAL_FONT.split(",")[0])
    return float(size[1]) if size else 8.0


def window_size() -> float:
    """The size `--window` starts foot at: the last zoom (layout.json's font_size) while
    the config still names the size it was zoomed from, else the config's size - so
    changing terminal_font resets the zoom."""
    zoomed = LAYOUT.get("font_size")
    return (
        float(zoomed)
        if zoomed and LAYOUT.get("font_size_from") == configured_size()
        else configured_size()
    )


def font_spec(size: float) -> str:
    """terminal_font at @size: the sizes in it scaled, everything else as written - other
    fontconfig options, and fallback fonts, which keep their size relative to the first."""
    scale = size / configured_size()
    fonts = []
    for i, written in enumerate(TERMINAL_FONT.split(",")):
        if found := re.search(r":size=([\d.]+)", written):
            start, end = found.span(1)
            fonts.append(f"{written[:start]}{float(found[1]) * scale:g}{written[end:]}")
        else:
            fonts.append(f"{written}:size={size:g}" if i == 0 else written)
    return ",".join(fonts)


def window_argv(options: Sequence[str] = ()) -> list[str]:
    """foot running gmine the way the launcher does: own app id (dock badge, window
    grouping), maximized, at the remembered font size, held open after a crash; gmine
    gets @options (the ones `--window` came with)."""
    stem = DESKTOP_ID.removesuffix(".desktop")
    return [
        "foot",
        f"--app-id={stem}-tui",
        "--maximized",
        f"--title={stem}",
        f"--font={font_spec(window_size())}",
        "bash",
        "-c",
        f"{shlex.join([*gmine_cmd(), *options])} || {_HOLD}",
    ]


def launch_window(options: Sequence[str] = ()) -> None:
    """`gmine --window`: replace this process with foot running gmine with @options (see
    window_argv); FONT_SIZE_ENV tells that gmine which size it was started at."""
    import shutil

    if not shutil.which("foot"):
        raise SystemExit("gmine --window needs foot (apt install foot); gmine runs in any terminal")
    argv = window_argv(options)
    os.environ[FONT_SIZE_ENV] = f"{window_size():g}"
    os.execvp(argv[0], argv)


def cell_pixels() -> tuple[float, float] | None:
    """The terminal's cell size in pixels from the pty's window size, which foot fills
    in; None where the terminal reports no pixels (or there is no terminal)."""
    import fcntl
    import struct
    import termios

    if sys.__stdout__ is None:
        return None
    try:
        rows, cols, xpix, ypix = struct.unpack(
            "HHHH", fcntl.ioctl(sys.__stdout__.fileno(), termios.TIOCGWINSZ, b"\0" * 8)
        )
    except OSError, ValueError:
        return None
    return (xpix / cols, ypix / rows) if rows and cols and xpix and ypix else None


SCALE_JUMP = 0.2  # a cell growing or shrinking more than this at once: another monitor


class ZoomMemo:
    """foot's zoom, kept across restarts. foot doesn't say its font size, but a zoom
    scales the cell: the size now is the size foot started with times the cell height
    now over the cell height then, in foot's 0.5-point steps. A new size goes to
    layout.json, with the configured size it was zoomed from, where `--window` picks
    it up next time.

    Moving the window to a monitor with another scale changes the cell too, without a
    zoom. One zoom step changes it by a pixel or so; a jump of more than SCALE_JUMP in
    one resize is taken as the monitor's, and only moves the reference."""

    def __init__(self, started: float, cell: tuple[float, float] | None) -> None:
        self.started = started
        self.cell = cell  # the cell at `started` points, on the current monitor
        self.last = cell

    def update(self, cell: tuple[float, float] | None) -> float | None:
        """The size @cell means, if it is new (then saved), else None."""
        if cell is None or self.cell is None or self.last is None:
            return None
        jump = cell[1] / self.last[1]
        self.last = cell
        if abs(jump - 1) > SCALE_JUMP:  # another monitor: same size, other pixels
            self.cell = (self.cell[0] * jump, self.cell[1] * jump)
            return None
        size = round(self.started * cell[1] / self.cell[1] * 2) / 2
        if size <= 0 or LAYOUT.get("font_size", self.started) == size:
            return None
        LAYOUT["font_size"] = size
        LAYOUT["font_size_from"] = configured_size()
        save_layout()
        return size


def install_desktop(autostart: bool = False, force: bool = False) -> None:
    """Generate the .desktop launcher (and optionally autostart) so notifications,
    dock badge and app-grid entry work. Driven by desktop_id / notify_icon config."""
    import shutil

    cmd = shlex.join(gmine_cmd(warn=True))
    stem = DESKTOP_ID.removesuffix(".desktop")
    app_id = f"{stem}-tui"  # must differ from the notify app-name ("gmine ")
    icon = _NOTIFY_ICON if os.path.exists(_NOTIFY_ICON) else "utilities-terminal"
    if shutil.which("foot"):
        term = ""  # gmine --window starts foot itself, at the last zoom
        wmclass = app_id
    elif shutil.which("gnome-terminal"):
        term = f"gnome-terminal --title={stem} --"
        wmclass = stem
        print(
            "note: gnome-terminal windows belong to gnome-terminal-server — the dock "
            "badge/window grouping may not attach; install 'foot' for full integration."
        )
    else:
        print("error: no supported terminal found (install 'foot' or 'gnome-terminal')")
        raise SystemExit(1)
    run = f"{cmd} --window" if not term else f'{term} bash -c "{cmd} || {_HOLD}"'

    def write(path: str, extra: str) -> bool:
        if os.path.exists(path) and not force:
            print(f"SKIP {path} exists — re-run with --force to overwrite")
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(f"""[Desktop Entry]
Type=Application
Version=1.0
Name={stem}
Comment=Gerrit changes TUI
Exec={run}
Icon={icon}
Terminal=false
Categories=Development;RevisionControl;
StartupNotify=true
StartupWMClass={wmclass}
{extra}""")
        print(f"wrote {path}")
        return True

    launcher = os.path.expanduser(f"~/.local/share/applications/{DESKTOP_ID}")
    write(launcher, "")
    if autostart:
        auto = os.path.expanduser(f"~/.config/autostart/{DESKTOP_ID}")
        auto_run = (
            f'bash -c "sleep 8; exec {run}"'
            if not term
            else run.replace('bash -c "', 'bash -c "sleep 8; ', 1)
        )
        if os.path.exists(auto) and not force:
            print(f"SKIP {auto} exists — re-run with --force to overwrite")
        else:
            os.makedirs(os.path.dirname(auto), exist_ok=True)
            with open(auto, "w") as f:
                f.write(f"""[Desktop Entry]
Type=Application
Version=1.0
Name={stem}
Comment=Open {stem} (Gerrit TUI) at login
Exec={auto_run}
Icon={icon}
Terminal=false
X-GNOME-Autostart-enabled=true
StartupNotify=false
StartupWMClass={wmclass}
""")
            print(f"wrote {auto}")
    try:
        subprocess.run(
            ["update-desktop-database", os.path.expanduser("~/.local/share/applications")],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except Exception:
        pass
    print(f"""
next steps:
  pin to the Ubuntu dock (badge + icon):
    gsettings set org.gnome.shell favorite-apps \
      "$(gsettings get org.gnome.shell favorite-apps | sed "s/]$/, '{DESKTOP_ID}']/")"
  desktop notifications need notify-send (apt install libnotify-bin);
  the dock badge needs python3-gi (preinstalled on Ubuntu) and Ubuntu's dock.""")
