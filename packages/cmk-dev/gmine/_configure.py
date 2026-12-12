# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

"""`gmine --configure`: the walkthrough that writes the config and stores the tokens."""

from __future__ import annotations

import argparse
import asyncio
import os
from typing import TYPE_CHECKING

from cmk_dev_lib.credentials.credentials import alookup_credentials, CredentialsError, store_secret
from cmk_dev_lib.gerrit.client import gerrit_env_vars, select_credentials
from cmk_dev_lib.gerrit.remote import ssh_query
from cmk_dev_lib.jira.client import alookup_token, select_token, store_token

from ._config import (
    ABSENCE_SECRET,
    CFG,
    CONFIG_FILE,
    CONFIG_SAMPLE,
    JIRA_API,
    JIRA_TOKEN_CMD,
    KEY_PRESET,
    KEY_PRESETS,
)
from ._desktop import install_desktop, install_url_handler
from ._net import find_remote, NET, remote

if TYPE_CHECKING:
    from collections.abc import Callable


# -------------------------------------------------------------------- --configure
def new_config_text() -> str:
    """A new config: the documented sample with every setting commented out, since
    active copies of the defaults would pin them and later default changes never
    reach that user."""
    return "".join(
        ln if not ln.strip() or ln.lstrip().startswith("#") else f"# {ln}"
        for ln in CONFIG_SAMPLE.splitlines(keepends=True)
    )


def config_update(text: str, settings: dict) -> str:
    """@text (TOML) with the top-level @settings set; comments and tables kept."""
    import tomlkit

    doc = tomlkit.parse(text)
    for key, value in settings.items():
        doc[key] = value
    return doc.as_string()


async def configure(args: argparse.Namespace) -> int:
    """Interactive setup: Gerrit connection and token, Jira token, absence calendar,
    key preset, desktop integration. Settings go to CONFIG_FILE; tokens and the feed
    URL go through cmk_dev_lib.credentials.credentials (keyring), found and asked for by the same helpers
    as at startup. Costs one ssh query and one REST call."""
    import getpass
    import shutil

    def ask(prompt: str, default: str = "") -> str:
        return input(f"  {prompt}" + (f" [{default}]" if default else "") + ": ").strip() or default

    def yes(prompt: str, default: bool) -> bool:
        a = input(f"  {prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        return a.startswith("y") if a else default

    def keep(what: str, store: Callable[..., None], *args: object, **kwargs: object) -> None:
        try:
            store(*args, **kwargs)
            print(f"  ✓ {what} stored in the keyring")
        except CredentialsError as exc:
            print(f"  ✗ {what} not stored: {exc}")

    exists = os.path.exists(CONFIG_FILE)
    text = open(CONFIG_FILE).read() if exists else new_config_text()
    settings: dict = {}
    print(f"gmine setup: settings go to {CONFIG_FILE}, tokens to the desktop keyring.")
    print("Enter keeps the value in [brackets]; run it again any time to change something.")

    print("\n1/5 Gerrit connection")
    r = remote()
    print(f"  {r.user}@{r.host}:{r.port} project {r.project or '-'}")
    if not yes("use this?", True):
        settings = {
            "gerrit_host": ask("host", r.host),
            "gerrit_user": ask("user", r.user),
            "gerrit_port": int(ask("ssh port", str(r.port))),
            "gerrit_project": ask("project", r.project),
        }
        CFG.update(settings)
        typed = argparse.Namespace(**{**vars(args), "gerrit_url": None, "project_name": None})
        NET.remote = r = await find_remote(typed)
    try:
        await ssh_query(r, "limit:1", options=())
        print("  ✓ ssh works")
    except Exception as exc:
        print(f"  ✗ ssh failed: {exc}")
        print(f"    add your public key at {r.https_url}/settings/#SSHKeys")

    print("\n2/5 Gerrit HTTP token (diffs, comments, votes)")
    if creds := await alookup_credentials(hostname=r.host, env_vars=gerrit_env_vars(args)):
        print(f"  ✓ found (--gerrit-*-var, ~/.netrc or the keyring) for {r.host}")
    else:  # the startup lookup, asking in the terminal and keeping the answer
        asked = argparse.Namespace(
            **{**vars(args), "gerrit_url": r.https_url, "store_credentials": "yes"}
        )
        _url, *found = await asyncio.to_thread(select_credentials, asked)
        creds = (found[0], found[1])
    NET.gerrit_credentials = creds
    try:
        me = await (await NET.gerrit()).current_account()
        print(f"  ✓ REST works, you are {me.name or me.username}")
    except Exception as exc:
        print(f"  ✗ REST failed ({exc}); without it gmine shows no diffs or comments")

    print("\n3/5 Jira token (moving tickets on submit)")
    command = JIRA_TOKEN_CMD or None
    shell_pat = os.environ.get("JIRA_PAT", "").strip()
    found_pat = await alookup_token(JIRA_API, token_command=command)
    if found_pat and found_pat != shell_pat:
        print("  ✓ found (jira_token_cmd, ~/.netrc or the keyring)")
    elif shell_pat:
        # a gmine started from the launcher or at login has no terminal environment
        print("  $JIRA_PAT is set here, but gmine started from the launcher won't see it")
        if yes("store it in the keyring too?", True):
            keep("Jira token", store_token, JIRA_API, shell_pat)
    elif yes("add a Jira token now?", False):
        await asyncio.to_thread(select_token, JIRA_API, token_command=command, store=True)

    print("\n4/5 Absence calendar (🌴 on reviewers who are out)")
    if await NET.vacation_url():
        print("  ✓ set (vacation_ical_url, $GMINE_VACATION_URL or the keyring)")
    elif url := getpass.getpass(
        "  paste the iCal link (Personio: Settings → Calendar → iCal link, absences;"
        " anyone holding it reads everyone's absences, so it stays hidden; Enter skips): "
    ).strip():
        keep("iCal link", store_secret, ABSENCE_SECRET, url, label="gmine absence calendar")

    print("\n5/5 Key preset (? in gmine lists the keys)")
    names = sorted(KEY_PRESETS, key=lambda n: n != "default")
    print("  default: gmine's own · vim: j/k g/G ctrl+d/u h/l · gerrit: the web UI's keys")
    choice = ask(" / ".join(names), KEY_PRESET if KEY_PRESET in KEY_PRESETS else "default")
    while choice not in KEY_PRESETS:
        choice = ask(f"one of {', '.join(names)}", "default")
    settings["key_preset"] = choice

    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        f.write(config_update(text, settings))
    print(f"\n✓ wrote {CONFIG_FILE}" + ("" if exists else " (the documented sample, commented)"))

    if shutil.which("foot") or shutil.which("gnome-terminal"):
        if yes("\nAdd a launcher, autostart and dock entry (notifications, badge)?", True):
            install_desktop(autostart=True)
        if yes("Open Gerrit change links in gmine (makes it the default browser)?", False):
            install_url_handler()
    print("\nDone. Start it with: gmine")
    return 0
