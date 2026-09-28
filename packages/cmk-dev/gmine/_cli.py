"""gmine's command line and main().

Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from cwz.gerrit_utils.client import (
    apply_common_gerrit_cli_args,
    gerrit_env_vars,
    select_credentials,
)
from cwz.gmine import netlog as request_log
from cwz.gmine.app import handle_open, run_app
from cwz.gmine.config import CFG, CONFIG_SAMPLE, CRASH_LOG, FAKE, MERGE_BRANCHES
from cwz.gmine.configure import configure
from cwz.gmine.desktop import (
    install_app_router,
    install_cdp_launcher,
    install_cdp_profile,
    install_desktop,
    install_url_handler,
    launch_window,
    list_apps,
    uninstall_url_handler,
)
from cwz.gmine.net import NET, find_remote, remote
from cwz.gmine.netlog import net_stats_report
from cwz.gmine.state import log_exit

_FAULT_FH = None  # the crash log, kept open for faulthandler (see main)


def absolute_dir(value: str) -> str:
    """argparse type for a directory given as an absolute path or ~/...: a relative one
    would quietly land under whatever the current directory happens to be."""
    if not os.path.isabs(os.path.expanduser(value)):
        raise argparse.ArgumentTypeError(f"{value!r}: give an absolute path or one under ~")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """gmine's command line. Without an action option it starts the TUI; an unknown
    option, two actions at once, or a modifier without its action is an error
    (argparse), not a silent start."""
    head, _, rest = (sys.modules["cwz.gmine"].__doc__ or "").partition("\n\n")
    parser = argparse.ArgumentParser(
        prog="gmine",
        description=head,
        epilog=rest,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # --gerrit-url / --project-name / --branch / --gerrit-*-var / --store-credentials, as
    # in the package's other Gerrit tools; unset, gmine's config and checkout decide
    apply_common_gerrit_cli_args(parser)
    # the config's keys are the defaults; without either, find_remote asks the checkout
    parser.set_defaults(
        gerrit_url=CFG.get("gerrit_url") or None,
        project_name=CFG.get("gerrit_project") or None,
        branch=None,
    )
    setup = parser.add_argument_group("setup and desktop integration (each runs and exits)")
    actions = setup.add_mutually_exclusive_group()  # one at a time: each runs and exits
    actions.add_argument(
        "--configure",
        action="store_true",
        help="walk through connection, tokens (kept in the keyring), keys and desktop",
    )
    actions.add_argument(
        "--config-sample", action="store_true", help="print a documented gmine.toml"
    )
    actions.add_argument(
        "--install-desktop", action="store_true", help="write the launcher .desktop file"
    )
    actions.add_argument(
        "--window",
        action="store_true",
        help="open gmine in its own foot window, at the font size it last had (the launcher)",
    )
    setup.add_argument(
        "--autostart", action="store_true", help="with --install-desktop: start at login too"
    )
    setup.add_argument(
        "--force", action="store_true", help="with --install-desktop: overwrite existing files"
    )
    actions.add_argument(
        "--install-url-handler",
        action="store_true",
        help="make gmine the default browser: Gerrit change links open in gmine",
    )
    actions.add_argument(
        "--uninstall-url-handler", action="store_true", help="undo --install-url-handler"
    )
    actions.add_argument("--open", metavar="URL", help="focus a Gerrit change link in gmine")
    actions.add_argument("--list-apps", action="store_true", help="ids for [[routes]] entries")
    actions.add_argument(
        "--install-app-router",
        action="store_true",
        help="Chrome extension that navigates an open app window",
    )
    actions.add_argument(
        "--install-cdp-launcher",
        nargs="?",
        const=9222,
        type=int,
        metavar="PORT",
        help="the same for a Chrome that blocks extensions (default port 9222)",
    )
    actions.add_argument(
        "--install-cdp-profile",
        nargs="?",
        const="~/.config/google-chrome-cdp",
        type=absolute_dir,
        metavar="DIR",
        help="move Chrome's data to DIR (absolute or ~/...) so its debugging port works"
        " (Chrome 136+)",
    )
    diag = parser.add_argument_group("request budget")
    diag.add_argument("--net-log", action="store_true", help="log every Gerrit request")
    actions.add_argument(
        "--net-stats", action="store_true", help="tally the request log (works while gmine runs)"
    )
    args = parser.parse_args(argv)
    if (args.autostart or args.force) and not args.install_desktop:
        parser.error("--autostart and --force go with --install-desktop")
    return args


def apply_connection_args(args: argparse.Namespace) -> None:
    """The command line's connection options: the Gerrit connection (find_remote), the
    environment source for its credentials, --branch leading the Merged tab."""
    NET.remote = asyncio.run(find_remote(args))
    NET.gerrit_env_vars = gerrit_env_vars(args)
    if args.branch:
        if args.branch in MERGE_BRANCHES:
            MERGE_BRANCHES.remove(args.branch)
        MERGE_BRANCHES.insert(0, args.branch)


def main() -> None:
    global _FAULT_FH
    args = parse_args()
    apply_connection_args(args)
    if args.list_apps:
        print(list_apps())
        raise SystemExit(0)
    if args.install_app_router:
        install_app_router()
        raise SystemExit(0)
    if args.install_cdp_launcher is not None:
        install_cdp_launcher(args.install_cdp_launcher)
        raise SystemExit(0)
    if args.install_cdp_profile is not None:
        install_cdp_profile(args.install_cdp_profile)
        raise SystemExit(0)
    if args.net_stats:
        print(net_stats_report())
        raise SystemExit(0)
    if args.net_log:
        request_log.NET_LOG_ON = True
    if args.open is not None:
        raise SystemExit(0 if asyncio.run(NET.closing(handle_open(args.open))) else 1)
    if args.configure:
        raise SystemExit(asyncio.run(NET.closing(configure(args))))
    if args.config_sample:
        print(CONFIG_SAMPLE, end="")
        raise SystemExit(0)
    if args.install_url_handler:
        install_url_handler()
        raise SystemExit(0)
    if args.uninstall_url_handler:
        uninstall_url_handler()
        raise SystemExit(0)
    if args.install_desktop:
        install_desktop(args.autostart, args.force)
        raise SystemExit(0)
    if args.window:
        launch_window([a for a in sys.argv[1:] if a != "--window"])  # does not return

    # gmine is a full-screen TUI: it needs an interactive terminal. Without one,
    # Textual's Linux input reader selects on stdin, which at EOF is *always*
    # reported readable — so it spins read()==EOF at 100% CPU forever (seen when
    # the launching terminal is closed but the process is orphaned). Bail early.
    if not sys.stdin.isatty():
        raise SystemExit("gmine needs an interactive terminal (stdin is not a tty)")
    if not FAKE:  # the other tools' lookup; asks once, before the TUI owns the terminal
        args.gerrit_url = remote().https_url
        _url, *creds = select_credentials(args)
        NET.gerrit_credentials = (creds[0], creds[1])

    # Closing the terminal sends SIGHUP. Python's default would terminate us, but
    # Textual installs its own handlers and can leave the orphaned process (and its
    # spinning input thread) alive — so force a hard exit on hangup.
    import signal

    def _hangup(*_: object) -> None:
        log_exit("SIGHUP (terminal window closed)")
        os._exit(0)

    signal.signal(signal.SIGHUP, _hangup)

    def _term(*_: object) -> None:  # log, then die exactly as before
        log_exit("SIGTERM")
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)

    signal.signal(signal.SIGTERM, _term)
    # native faults (segfault/abort in a C extension) bypass every Python handler
    import faulthandler

    try:
        os.makedirs(os.path.dirname(CRASH_LOG), exist_ok=True)
        _FAULT_FH = open(CRASH_LOG, "a")  # kept open for the process lifetime
        faulthandler.enable(file=_FAULT_FH, all_threads=True)
    except OSError:
        pass

    run_app()


if __name__ == "__main__":
    main()
