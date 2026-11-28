#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Checkmk development script to manage Werks"""

import argparse
import datetime
import errno
import getpass
import logging
import os
import shlex
import subprocess
import sys
import traceback
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal, NamedTuple

from rich.console import Console

from .. import parse_werk
from ..config import BaseConfig
from ..convert import werkv2_to_werkv3
from ..flavor import Flavor
from ..flavor_registry import get_flavor, load_config
from ..format import format_as_markdown_werk
from ..parse import WerkMetadata, WerkV2ParseResult, WerkV3ParseResult
from .id_log import get_werk_id_logger
from .id_pool import (
    dump_stash_to_file,
    load_or_update_stash,
    load_stash_from_file,
    make_paths_object,
    migrate_werk_ids_file,
    WerkIDsClient,
    write_secret,
)
from .id_pool import (
    Paths as Paths,
)
from .in_out_elements import (
    ask_user_if_not_provided,
    bail_out,
    get_input,
    get_tty_size,
    grep_colors,
    TTY_BG_WHITE,
    TTY_BLUE,
    TTY_BOLD,
    TTY_CYAN,
    TTY_GREEN,
    TTY_NORMAL,
    TTY_RED,
)
from .status import collect_status, render_json, render_status
from .werk import Werk, WerkId

WerkVersion = Literal["v1", "markdown"]


@dataclass(frozen=True)
class Context:
    config: BaseConfig
    flavor: Flavor


_REDIRECTED_WIDTH = 200


def parse_arguments(argv: Sequence[str], ctx: Context) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command")
    subparsers.required = True

    # INIT
    parser_init = subparsers.add_parser(
        "init",
        help="Initialize secret for reserving werk ids and migrate the legacy stash file.",
    )
    parser_init.set_defaults(func=lambda ctx, _args: main_init(ctx))

    # BLAME
    parser_blame = subparsers.add_parser("blame", help="Show who worked on a Werk")
    parser_blame.add_argument(
        "id",
        nargs="?",
        type=int,
        help="Werk ID",
        default=None,
    )
    parser_blame.set_defaults(func=main_blame)

    # DELETE
    parser_delete = subparsers.add_parser("delete", help="delete Werk(s)")
    parser_delete.add_argument(
        "id",
        nargs="+",
        type=int,
        help="Werk ID",
    )
    parser_delete.set_defaults(func=main_delete)

    # EDIT
    parser_edit = subparsers.add_parser("edit", help="open Werk in editor")
    parser_edit.add_argument(
        "id",
        nargs="?",
        type=int,
        help="Werk ID (defaults to newest)",
    )
    parser_edit.set_defaults(func=main_edit)

    # EXPORT
    parser_export = subparsers.add_parser("export", help="List Werks")
    parser_export.add_argument(
        "-r",
        "--reverse",
        action="store_true",
        help="reverse order",
    )
    parser_export.add_argument(
        "filter",
        nargs="*",
        help="filter for edition, component, state, class, or target version",
    )
    parser_export.set_defaults(func=lambda ctx, args: main_list(ctx, args, "csv"))

    # GREP
    parser_grep = subparsers.add_parser(
        "grep",
        help="show Werks containing all of the given keywords",
    )
    parser_grep.add_argument("-v", "--verbose", action="store_true")
    parser_grep.add_argument(
        "keywords",
        nargs="+",
        help="keywords to grep",
    )
    parser_grep.set_defaults(func=main_grep)

    # IDS (removed)
    parser_ids = subparsers.add_parser("ids", help="[Removed] Please use 'status' instead")
    # 'count', '--no-commit' and '--json' are only accepted so that invocations from the
    # days of manual reservation run 'status' instead of failing with an argparse error
    parser_ids.add_argument("count", nargs="?", type=int, help=argparse.SUPPRESS)
    parser_ids.add_argument("-n", "--no-commit", action="store_true", help=argparse.SUPPRESS)
    parser_ids.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    parser_ids.set_defaults(func=main_status)

    # LIST
    parser_list = subparsers.add_parser("list", help="List Werks")
    parser_list.add_argument(
        "-r",
        "--reverse",
        action="store_true",
        help="reverse order",
    )
    parser_list.add_argument(
        "filter",
        nargs="*",
        help="filter for edition, component, state, class, or target version",
    )
    parser_list.set_defaults(func=lambda ctx, args: main_list(ctx, args, "console"))

    # NEW
    parser_new = subparsers.add_parser("new", help="Create a new Werk")
    parser_new.add_argument(
        "custom_files",
        nargs="*",
        help="files passed to 'git commit'",
    )
    parser_new.add_argument(
        "--title",
        help="Werk title",
    )
    parser_new.add_argument(
        "--class",
        dest="class_",
        choices=[item[0] for item in ctx.config.classes],
        help="Werk class",
    )
    if ctx.config.edition_choices():
        parser_new.add_argument(
            "--edition",
            choices=[item[0] for item in ctx.config.edition_choices()],
            help="Checkmk edition",
        )
    parser_new.add_argument(
        "--component",
        # Can't use components_of here, because it needs the edition which is an argument itself
        # But will be validated in main_create before creating the Werk
        choices=[item[0] for item in ctx.config.all_components()],
        help="Component name (see .werks/config)",
    )
    parser_new.add_argument(
        "--level",
        choices=[item[0] for item in ctx.config.levels],
        help="Werk level",
    )
    parser_new.add_argument(
        "--compatible",
        choices=[item[0] for item in ctx.config.compatible],
        help="Compatibility",
    )
    parser_new.add_argument(
        "--description-file",
        type=Path,
        help="Read description from file. Provide absolute path",
    )
    parser_new.add_argument(
        "--non-interactive",
        action="store_true",
        help="Run in non-interactive mode. Will fail if required information is missing.",
    )
    parser_new.add_argument(
        "-n",
        "--no-commit",
        action="store_true",
        help="do not commit at the end",
    )
    parser_new.set_defaults(func=main_new)

    # PICK
    parser_pick = subparsers.add_parser(
        "pick",
        aliases=["cherry-pick"],
        help="Pick these Werks",
    )
    parser_pick.add_argument(
        "-n",
        "--no-commit",
        action="store_true",
        help="do not commit at the end",
    )
    parser_pick.add_argument(
        "commit",
        nargs="+",
        help="Pick these commits",
    )
    parser_pick.set_defaults(func=main_pick)

    # SHOW
    parser_show = subparsers.add_parser("show", help="Show several Werks")
    parser_show.add_argument(
        "ids",
        nargs="*",
        help="Show these Werks, or 'all' for all, of leave out for last",
    )
    parser_show.set_defaults(func=main_show)

    # STATUS
    parser_status = subparsers.add_parser(
        "status", help="Show the state of your werk ID setup and any problems with it"
    )
    parser_status.add_argument(
        "--json",
        action="store_true",
        help="print a machine readable JSON document instead of the tables",
    )
    parser_status.set_defaults(func=main_status)

    # PREVIEW
    parser_preview = subparsers.add_parser("preview", help="Preview html rendering of a Werk")
    parser_preview.add_argument(
        "id",
    )
    parser_preview.set_defaults(func=main_preview)

    # MEISTERWERK (removed)
    parser_meisterwerk = subparsers.add_parser(
        "meisterwerk", help="[Removed] The meisterwerk service has been shut down"
    )
    parser_meisterwerk.set_defaults(func=main_meisterwerk_removed)

    # URL
    parser_url = subparsers.add_parser("url", help="Show the online URL of a Werk")
    parser_url.add_argument("id", type=int, help="Werk ID")
    parser_url.set_defaults(func=main_url)

    return parser.parse_args(argv)


def werk_path_by_id(werk_id: WerkId) -> Path:
    # NOTE: this only works for existing werks!
    path = Path(str(werk_id.id))
    if path.exists():
        return path
    path = Path(f"{werk_id.id}.md")
    if path.exists():
        return path
    raise RuntimeError(f"Can not find Werk with id={werk_id.id}")


BASE_DIR = ""


def goto_werksdir() -> None:
    global BASE_DIR
    BASE_DIR = os.path.abspath(".")
    while not os.path.exists(".werks") and os.path.abspath(".") != "/":
        os.chdir("..")

    try:
        os.chdir(".werks")
    except OSError:
        sys.stderr.write("Cannot find directory .werks\n")
        sys.exit(1)


def get_last_werk() -> WerkId:
    try:
        with open(".last", encoding="utf-8") as f_last:
            return WerkId(int(f_last.read()))
    except Exception as e:
        raise RuntimeError("No last Werk known. Please specify id.") from e


def load_context() -> Context:
    config = load_config(Path("config"), Path(".."))
    return Context(config=config, flavor=get_flavor(config.flavor))


def load_werks(ctx: Context) -> dict[WerkId, Werk]:
    werks = {}
    for entry in Path(".").iterdir():
        if (werk_id := entry.name.removesuffix(".md")).isdigit():
            try:
                werks[WerkId(int(werk_id))] = load_werk(ctx, entry)
            except Exception as e:
                sys.stderr.write(f"ERROR: Skipping invalid Werk {werk_id}: {e}\n")
    return werks


def save_last_werkid(wid: WerkId) -> None:
    try:
        with open(".last", "w", encoding="utf-8") as f:
            f.write(f"{wid}\n")
    except OSError:
        pass


@cache
def git_modified_files() -> set[WerkId]:
    # this is called from `werk list` via werk_is_modified
    # so we can assume, that this won't change during runtime of this script
    modified = set()
    for line in os.popen("git status --porcelain"):  # type: ignore[deprecated]  # noqa: S605
        if line[0] in "AM" and ".werks/" in line:
            try:
                wid = line.rsplit("/", 1)[-1].strip().removesuffix(".md")
                modified.add(WerkId(int(wid)))
            except Exception:
                pass
    return modified


def werk_is_modified(werkid: WerkId) -> bool:
    return werkid in git_modified_files()


def werk_exists(werkid: WerkId) -> bool:
    return os.path.exists(str(werkid)) or os.path.exists(f"{werkid}.md")


def load_werk(ctx: Context, werk_path: Path) -> Werk:
    parsed = parse_werk(
        file_content=werk_path.read_text(encoding="utf-8"),
        file_name=werk_path.name,
        v1_defaults=ctx.flavor.v1_defaults,
    )

    if "version" not in parsed.metadata:
        metadata: WerkMetadata = {
            **parsed.metadata,
            "version": ctx.config.current_version,
        }
        if isinstance(parsed, WerkV2ParseResult):
            parsed = WerkV2ParseResult(metadata, parsed.description)
        else:
            parsed = WerkV3ParseResult(metadata, parsed.description)

    return Werk(
        path=werk_path,
        id=WerkId(int(werk_path.name.removesuffix(".md"))),
        content=parsed,
    )


def save_werk(werk: Werk, werk_version: WerkVersion, destination: Path | None = None) -> None:
    if destination is None:
        destination = werk.path
    with destination.open("w") as f:
        if werk_version == "markdown":
            f.write(format_as_markdown_werk(werk.content))
        else:
            raise NotImplementedError(
                "Writing v1 Werks is no longer supported. "
                "Please use the Werk tool of the 2.2.0 branch.\n"
                "Contact the component owner of 'Development Tools' if this blocks you."
            )

    save_last_werkid(werk.id)


def _adapt_picked_werk(ctx: Context, werk_path: Path, werk_version: WerkVersion) -> None:
    werk = load_werk(ctx, werk_path)
    content = werk.content
    if isinstance(content, WerkV2ParseResult):
        content = werkv2_to_werkv3(content, ctx.config)
    content.metadata.pop("version", None)
    save_werk(werk._replace(content=content), werk_version)
    _git_add(werk_path)


def _git_add(werk_path: Path) -> None:
    os.system(f"git add {werk_path}")  # noqa: S605


def git_move(source: Path, destination: Path) -> None:
    subprocess.check_call(["git", "mv", str(source), str(destination)])


def git_commit(ctx: Context, werk: Werk, custom_files: Sequence[str]) -> None:
    title = werk.content.metadata["title"]
    for classid, _classname, prefix in ctx.config.classes:
        if werk.content.metadata["class"] == classid and prefix:
            title = f"{prefix} {title}"

    title = f"{werk.content.metadata['id'].rjust(5, '0')} {title}"

    if custom_files:
        files_to_commit = [*custom_files, f"{git_top_level()}/.werks"]

        os.chdir(BASE_DIR)
        cmd = "git commit {} -m {}".format(
            " ".join(files_to_commit),
            shlex.quote(title + "\n\n" + werk.content.description),
        )
        os.system(cmd)  # noqa: S605

    else:
        if something_in_git_index():
            dash_a = ""
            os.system(f"cd '{git_top_level()}' ; git add .werks")  # noqa: S605
        else:
            dash_a = "-a"

        cmd = "git commit {} -m {}".format(
            dash_a,
            shlex.quote(title + "\n\n" + werk.content.description),
        )
        os.system(cmd)  # noqa: S605


def git_top_level() -> str:
    with subprocess.Popen(["git", "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE) as info:
        return info.communicate()[0].decode().split()[0]


def something_in_git_index() -> bool:
    status = subprocess.run(
        ["git", "status", "--porcelain"], stdout=subprocess.PIPE, text=True, check=False
    ).stdout
    return any(line[0] == "M" for line in status.splitlines())


def _launcher() -> str:
    # Bazel runs the tool out of a runfiles tree; the venv entry point does not.
    return "bazel" if "RUNFILES_DIR" in os.environ else "venv"


def list_werk(werk: Werk) -> None:
    bold = TTY_BOLD + TTY_CYAN + "(*) " if werk_is_modified(werk.id) else ""
    _lines, cols = get_tty_size()
    title = werk.content.metadata["title"][: cols - 45]
    sys.stdout.write(
        f"{format_werk_id(werk.id)} "
        f"{str(werk.date.date()):9} "
        f"{colored_class(werk.content.metadata['class'], 8)} "
        f"{werk.content.metadata.get('edition', ''):3} "
        f"{werk.content.metadata['component']:13} "
        f"{werk.content.metadata['compatible']:6} "
        f"{TTY_BOLD}{werk.content.metadata['level']}{TTY_NORMAL} "
        f"{werk.content.metadata['version']:8} "
        f"{bold}{title}{TTY_NORMAL}\n"
    )


def format_werk_id(werk_id: WerkId) -> str:
    return TTY_BG_WHITE + TTY_BLUE + f"{werk_id}" + TTY_NORMAL


def colored_class(classname: str, digits: int) -> str:
    if classname == "fix":
        return TTY_BOLD + TTY_RED + ("%-" + str(digits) + "s") % classname + TTY_NORMAL
    return ("%-" + str(digits) + "s") % classname


def show_werk(werk: Werk) -> None:
    list_werk(werk)
    sys.stdout.write(f"\n{werk.content.description}\n")


_FilterKey = Literal["edition", "component", "level", "class", "version", "compatible"]


def main_list(ctx: Context, args: argparse.Namespace, fmt: str) -> None:
    # arguments are tags from state, component and class. Multiple values
    # in one class are orred. Multiple types are anded.

    werks: list[Werk] = list(load_werks(ctx).values())
    versions = sorted(
        {werk.content.metadata.get("version") or ctx.config.current_version for werk in werks}
    )

    filters: dict[_FilterKey, list[str]] = {}
    candidates: Sequence[tuple[_FilterKey, Sequence[str]]] = [
        ("edition", [name for name, _title in ctx.config.edition_choices()]),
        ("component", [name for name, _title in ctx.config.all_components()]),
        ("level", [name for name, _title in ctx.config.levels]),
        ("class", [name for name, _title, _prefix in ctx.config.classes]),
        ("version", versions),
        ("compatible", [name for name, _title in ctx.config.compatible]),
    ]

    for a in args.filter:
        if a == "current":
            a = ctx.config.current_version

        hit = False
        for tp, values in candidates:
            for v in values:
                if v.startswith(a):
                    entries = filters.get(tp, [])
                    entries.append(v)
                    filters[tp] = entries
                    hit = True
                    break
            if hit:
                break
        if not hit:
            bail_out(
                f"No such edition, component, state, class, or target version: {a}",
                0,
            )

    # Filter
    newwerks = []
    for werk in werks:
        skip = False
        for tp, entries in filters.items():
            value = werk.content.metadata[tp]
            if tp == "edition" and value is not None:
                try:
                    value = ctx.config.migrate_edition(value)
                except ValueError as e:
                    bail_out(f"Werk {werk.id}: {e}")
            if value not in entries:
                skip = True
                break
        if not skip:
            newwerks.append(werk)

    werks = sorted(newwerks, key=lambda w: w.date, reverse=args.reverse)

    # Output
    if fmt == "console":
        for werk in werks:
            list_werk(werk)
    else:
        output_csv(ctx, werks)


# CSV Table has the following columns:
# Component;ID;Title;Class;Effort
def output_csv(ctx: Context, werks: list[Werk]) -> None:
    def line(*parts: int | str) -> None:
        sys.stdout.write('"' + '";"'.join(map(str, parts)) + '"\n')

    for nr, entry in enumerate(ctx.config.components, start=1):
        if len(entry) != 2:
            bail_out(f"invalid component {entry!r}")
        name, alias = entry

        line("", "", "", "", "")

        total_effort = 0
        for werk in werks:
            if werk.content.metadata["component"] == name:
                total_effort += werk_effort(werk)
        line("", f"{nr}. {alias}", "", total_effort)

        for werk in werks:
            if werk.content.metadata["component"] == name:
                line(
                    werk.content.metadata["id"],
                    werk.content.metadata["title"],
                    werk_class(ctx, werk),
                    werk_effort(werk),
                )
                line(
                    "",
                    werk.content.description.replace("\n", " ").replace('"', "'"),
                    "",
                    "",
                )


def werk_class(ctx: Context, werk: Werk) -> str:
    cl = werk.content.metadata["class"]
    for class_id, class_name, _prefix in ctx.config.classes:
        if class_id == cl:
            return class_name
    return cl


def werk_effort(werk: Werk) -> int:
    return int(werk.content.metadata.get("effort", "0"))


def main_show(ctx: Context, args: argparse.Namespace) -> None:
    if "all" in args.ids:
        ids = list(load_werks(ctx).keys())
    else:
        ids = [WerkId(i) for i in args.ids] or [get_last_werk()]

    for wid in ids:
        if wid != ids[0]:
            sys.stdout.write(
                "-------------------------------------------------------------------------------\n"
            )
        show_werk(load_werk(ctx, werk_path_by_id(wid)))
    save_last_werkid(ids[-1])


_SECURITY_WERK_DESCRIPTION_TEMPLATE = """\
<!--
TODO: Please fill in the template below. Reach out to team security for help and missing info.
Remove this and the other comments.
-->

<!--
Description of the problem and fix, as usual. Feel free to use sub-sections.
-->
<PROBLEM DESCRIPTION>

### Who is Affected

<!--
Help users understand if this issue is relevant to their setup. Often, everyone is affected. Then say just that.
However, if only some editions, specific configurations or optional components are affected it helps users a lot to know that their setup is safe.
-->
<AFFECTED SETUPS>

### Affected Checkmk Versions

<!--
List all versions affected, regardless if they receive the fix or not.
Start from the most recent release (including beta releases) until most recent EOL, inclusive.
-->
* 2.5.0
* 2.4.0
* 2.3.0
* 2.2.0 (EOL)

### Vulnerability Management

We have rated the issue with a CVSS Score of <CVSS SCORE> <SEVERITY> (`CVSS:4.0/<VECTOR>`) and assigned `<CVE ID>`.

We thank <REPORTER NAME> (<AFFILIATION>) for reporting this issue.
<!-- Or: This issue was found by internal review. -->
<!-- Or: This issue was found in a commissioned penetration test conducted by <PENTESTER COMPANY>. -->

### Indicators of Compromise

<!--
Describe how users can check if the vulnerability has been exploited on their system (usually checking specific logs, files, ...).
Leave out the whole section if nothing can be said.
-->
<INDICATORS>

### Mitigations

<!--
Can users take any mitigating measures besides updating? For example disabling affected features.
Leave out the whole section if nothing can be said.
-->
<MITIGATIONS>

"""

WERK_NOTES = """
    .---Werk----------------------------------------------------------------------.
    |                                                                             |
    |             The Werk is intended for the user/admin!!                       |
    |                                                                             |
    |    It should be obvious from the title if a user/admin is affected.         |
    |    Describe what needs to be done in the details. You can also note if no   |
    |    user interaction is required. If necessary, add technical details.       |
    |                                                                             |
    '-----------------------------------------------------------------------------'

"""


def main_new(ctx: Context, args: argparse.Namespace) -> None:
    editions = ctx.config.edition_choices()
    if args.non_interactive:
        required = {
            "--title": args.title,
            "--class": args.class_,
            **({"--edition": args.edition} if editions else {}),
            "--component": args.component,
            "--level": args.level,
            "--compatible": args.compatible,
            "--description-file": args.description_file,
        }
        if not all(required.values()):
            *others, last = required
            bail_out(
                "In non-interactive mode, all of the following arguments are required: "
                f"{', '.join(others)}, and {last}.\n"
            )
    else:
        sys.stdout.write(TTY_GREEN + WERK_NOTES + TTY_NORMAL)

    paths = make_paths_object(Path.home())
    log = get_werk_id_logger(paths.log_file)
    stash = load_or_update_stash(
        paths, WerkIDsClient(ctx.config.werk_ids_server_url), log, _launcher()
    )
    werk_id = stash.pick_id()

    metadata: WerkMetadata = {}
    metadata["id"] = str(werk_id)
    metadata["date"] = datetime.datetime.now(datetime.UTC).isoformat()
    metadata["title"] = args.title or get_input("Title")
    if metadata["title"] == "":
        sys.stderr.write("Cancelled.\n")
        sys.exit(0)
    metadata["class"] = ask_user_if_not_provided("Class", ctx.config.classes, args.class_)
    edition = None
    if editions:
        edition = metadata["edition"] = ask_user_if_not_provided("Edition", editions, args.edition)
    metadata["component"] = ask_user_if_not_provided(
        "Component", ctx.config.components_of(edition), args.component
    )
    metadata["level"] = ask_user_if_not_provided("Level", ctx.config.levels, args.level)
    # For now, we want to display the legacy values "compat" and "incomp" in the choice, to not
    # break existing workflows of users, but we keep the impact minimal by only translating them
    # back and forth locally here.
    yes = ctx.config.compatible[0][0]
    no = ctx.config.compatible[1][0]
    metadata["compatible"] = {"compat": yes, "incomp": no}[
        ask_user_if_not_provided(
            "Compatible",
            ["compat", "incomp"],
            {yes: "compat", no: "incomp"}.get(args.compatible),
        )
    ]
    if args.description_file:
        description = args.description_file.read_text(encoding="utf-8")
    elif metadata["class"] == "security":
        description = _SECURITY_WERK_DESCRIPTION_TEMPLATE
    else:
        # Interactive modes opens the editor, so the user can add
        # the description to the freshly created werk
        description = "\n"

    werk_path = get_werk_filename(werk_id, get_werk_file_version())
    werk = Werk(
        id=werk_id,
        path=werk_path,
        content=WerkV3ParseResult(metadata=metadata, description=description),
    )
    save_werk(werk, get_werk_file_version())

    if args.non_interactive:
        if ctx.config.create_commit and not args.no_commit:
            _git_add(werk_path)
            git_commit(ctx, werk, args.custom_files)
    else:
        edit_werk(ctx, werk_path, args.custom_files, commit=not args.no_commit)

    stash.free_id(werk_id)
    dump_stash_to_file(paths, stash)
    log.info(
        "launcher:%(launcher)s, action:new, werk ID:%(werk_id)s, werk file:%(werk_file)s",
        {
            "launcher": _launcher(),
            "werk_id": werk_id,
            "werk_file": werk_path.resolve(),
        },
    )

    sys.stdout.write(f"Werk {format_werk_id(werk_id)} saved.\n")
    sys.stderr.write(
        "NOTE: It is your responsibility to verify the Werk quality.\n"
        "You can use the '/werk' Claude Code skill for automated checks.\n"
    )


def main_meisterwerk_removed(_ctx: Context, _args: argparse.Namespace) -> None:
    sys.stderr.write(
        "ERROR: The 'meisterwerk' service has been shut down and this subcommand has been removed.\n"
        "Please use the '/werk' skill in Claude Code instead.\n"
    )
    sys.exit(1)


def get_werk_arg(ctx: Context, arg: WerkId | None) -> WerkId:
    wid = get_last_werk() if arg is None else arg

    load_werk(ctx, werk_path_by_id(wid))
    save_last_werkid(wid)
    return wid


def main_init(ctx: Context) -> None:
    werk_ids_client = WerkIDsClient(ctx.config.werk_ids_server_url)

    if not werk_ids_client.ensure_connection():
        return

    paths = make_paths_object(Path.home())
    log = get_werk_id_logger(paths.log_file)

    if paths.secret_file.exists() and werk_ids_client.test_connection(paths.secret_file):
        sys.stdout.write("Everything is fine.\n")
        # The secret is already valid, so migrate any leftover legacy file (e.g. when
        # both a legacy and a new stash file are present) instead of leaving it behind.
        if paths.legacy_stash_file.exists():
            migrate_werk_ids_file(paths, log, _launcher())
        return

    while True:
        secret = getpass.getpass("Secret (Bitwarden: Werk IDs reservation secret): ")
        write_secret(paths.secret_file, secret)

        # Only migrate the legacy file once the secret is confirmed correct. A wrong
        # secret leaves the legacy stash untouched, so it stays usable for 'werk create'.
        if werk_ids_client.test_connection(paths.secret_file):
            migrate_werk_ids_file(paths, log, _launcher())
            break

    sys.stdout.write(
        "Successfully migrated werk IDs. From now on the manual reservation of werk IDs is not "
        "needed anymore, using 'werk new' is enough.\n"
    )


def main_status(ctx: Context, args: argparse.Namespace) -> None:
    config = ctx.config
    home = Path.home()
    paths = make_paths_object(home)
    status = collect_status(
        home=home,
        paths=paths,
        server_url=config.werk_ids_server_url,
        server_status=(
            WerkIDsClient(config.werk_ids_server_url).check(paths.secret_file)
            if paths.secret_file.exists()
            else None
        ),
        werk_exists=werk_exists,
    )
    if args.json:
        sys.stdout.write(render_json(home, status) + "\n")
    else:
        # Redirected output falls back to 80 columns in rich, which folds the paths.
        render_status(
            home, status, Console(width=None if sys.stdout.isatty() else _REDIRECTED_WIDTH)
        )
    if status.has_errors:
        sys.exit(1)


def main_blame(ctx: Context, args: argparse.Namespace) -> None:
    wid = get_werk_arg(ctx, None if args.id is None else WerkId(args.id))
    os.system(f"git blame {werk_path_by_id(wid)}")  # noqa: S605


def main_url(ctx: Context, args: argparse.Namespace) -> None:
    wid = get_werk_arg(ctx, WerkId(args.id))
    sys.stdout.write(ctx.config.online_url % wid.id + "\n")


def main_delete(ctx: Context, args: argparse.Namespace) -> None:
    paths = make_paths_object(Path.home())
    log = get_werk_id_logger(paths.log_file)
    for werk_id in [WerkId(i) for i in args.id]:
        if not werk_exists(werk_id):
            bail_out(f"There is no Werk {format_werk_id(werk_id)}.")

        werk_path = werk_path_by_id(werk_id)
        werk_to_be_removed_title = load_werk(ctx, werk_path).content.metadata["title"]
        try:
            subprocess.check_call(["git", "rm", "-f", f"{werk_path}"])
        except subprocess.CalledProcessError as exc:
            sys.stdout.write(f"Error removing Werk file: {exc}.\n")
            continue
        sys.stdout.write(f"Deleted Werk {format_werk_id(werk_id)} ({werk_to_be_removed_title}).\n")
        stash = load_stash_from_file(paths)
        stash.add_ids([werk_id])
        dump_stash_to_file(paths, stash)
        log.info(
            "launcher:%(launcher)s, action:delete, werk ID:%(werk_id)s",
            {
                "launcher": _launcher(),
                "werk_id": werk_id,
            },
        )
        sys.stdout.write(f"You lucky bastard now own the Werk ID {format_werk_id(werk_id)}.\n")


def grep(line: str, kw: str, n: int) -> str | None:
    lc = kw.lower()
    i = line.lower().find(lc)
    if i == -1:
        return None
    col = grep_colors[n % len(grep_colors)]
    return line[0:i] + col + line[i : i + len(kw)] + TTY_NORMAL + line[i + len(kw) :]


def main_grep(ctx: Context, args: argparse.Namespace) -> None:
    for werk in load_werks(ctx).values():
        one_kw_didnt_match = False
        title = werk.content.metadata["title"]
        lines = werk.content.description.split("\n")
        bodylines = set()

        # *all* of the keywords must match in order for the
        # werk to be displayed
        for i, kw in enumerate(args.keywords, start=1):
            this_kw_matched = False

            # look for keyword in title
            match = grep(title, kw, i)
            if match:
                werk.content.metadata["title"] = match
                title = match
                this_kw_matched = True

            # look for keyword in description
            for j, line in enumerate(lines):
                match = grep(line, kw, i)
                if match:
                    bodylines.add(j)
                    lines[j] = match
                    this_kw_matched = True

            if not this_kw_matched:
                one_kw_didnt_match = True

        if not one_kw_didnt_match:
            list_werk(werk)
            if args.verbose:
                for x in sorted(bodylines):
                    sys.stdout.write(f"  {lines[x]}\n")


def main_edit(ctx: Context, args: argparse.Namespace) -> None:
    werkid = WerkId(args.id) if args.id is not None else get_last_werk()
    edit_werk(
        ctx, werk_path_by_id(werkid), None, commit=False
    )  # custom files are pointless if commit=False
    save_last_werkid(werkid)


def _edit_until_loadable(ctx: Context, editor: str, werk_path: Path) -> Werk:
    initial_werk_text = werk_path.read_text(encoding="utf-8")
    number_of_lines_in_werk = initial_werk_text.count("\n")

    while True:
        if os.system(f"bash -c '{editor} +{number_of_lines_in_werk} {werk_path}'") != 0:  # noqa: S605
            bail_out("Editor returned error, something is very wrong!")

        try:
            werk = load_werk(ctx, werk_path)
            ctx.flavor.load_werk(file_content=werk.path.read_text(), file_name=werk.path.name)
            return werk
        except Exception:
            sys.stdout.write(initial_werk_text + "\n\n")
            sys.stdout.write(traceback.format_exc() + "\n\n")
            sys.stdout.write(
                "Could not load the Werk, see exception above.\n"
                "You may copy the initial Werk text above the exception to fix your Werk.\n"
                "Will reopen the editor, after you acknowledged with enter\n"
            )
            input()


def edit_werk(
    ctx: Context, werk_path: Path, custom_files: list[str] | None = None, commit: bool = True
) -> None:
    if custom_files is None:
        custom_files = []
    if not werk_path.exists():
        bail_out("No Werk with this id.")
    editor = os.getenv("EDITOR")
    if not editor:
        for p in ["/usr/bin/editor", "/usr/bin/vim", "/bin/vi"]:
            if os.path.exists(p):
                editor = p
                break
    if not editor:
        bail_out("No editor available (please set EDITOR).\n")

    werk = _edit_until_loadable(ctx, editor, werk_path)

    _git_add(werk_path)
    if commit and ctx.config.create_commit:
        git_commit(ctx, werk, custom_files)


def main_pick(ctx: Context, args: argparse.Namespace) -> None:
    paths = make_paths_object(Path.home())
    log = get_werk_id_logger(paths.log_file)
    for commit_id in args.commit:
        werk_cherry_pick(ctx, commit_id, args.no_commit, get_werk_file_version(), log)


class WerkToPick(NamedTuple):
    id: WerkId
    source: Path
    destination: Path


def werk_cherry_pick(
    ctx: Context,
    commit_id: str,
    no_commit: bool,
    werk_version: WerkVersion,
    log: logging.Logger,
) -> None:
    # First get the werk_id
    try:
        result = subprocess.run(
            ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", commit_id],
            capture_output=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        sys.stderr.buffer.write(exc.stderr)
        sys.exit(exc.returncode)
    found_werk_path: WerkToPick | None = None
    for line in result.stdout.splitlines():
        filename = Path(line.decode("utf-8"))
        if filename.parent.name == ".werks" and filename.name.removesuffix(".md").isdigit():
            # we os.chdir into the werks folder, so now we can not use the git paths as is
            werk_id = WerkId(int(filename.name.removesuffix(".md")))
            found_werk_path = WerkToPick(
                id=werk_id,
                source=Path(filename.name),
                destination=get_werk_filename(werk_id, werk_version),
            )

    if found_werk_path is not None and (
        found_werk_path.source.exists() or found_werk_path.destination.exists()
    ):
        bail_out(
            f"Trying to pick Werk {found_werk_path.source} to {found_werk_path.destination}, "
            "but Werk already present. Aborted."
        )

    # Cherry-pick the commit in question from the other branch
    cmd = ["git", "cherry-pick"]
    if no_commit:
        cmd.append("--no-commit")
    cmd.append(commit_id)
    pick = subprocess.run(cmd, check=False)

    if found_werk_path is not None:
        # maybe we need to adapt the filename:
        if found_werk_path.source.suffix != found_werk_path.destination.suffix:
            # but this also means we need to change the content
            werk = load_werk(ctx, found_werk_path.source)
            git_move(found_werk_path.source, found_werk_path.destination)
            save_werk(werk, werk_version, found_werk_path.destination)
            # git add will be executed by _adapt_picked_werk

        # Adapt the werk before checking the pick return code.
        # Otherwise the dev may forget to remove the version
        _adapt_picked_werk(ctx, found_werk_path.destination, werk_version)
        log.info(
            "launcher:%(launcher)s, action:pick, werk ID:%(werk_id)s, werk file:%(werk_file)s",
            {
                "launcher": _launcher(),
                "werk_id": found_werk_path.id,
                "werk_file": found_werk_path.destination.resolve(),
            },
        )
        sys.stdout.write(
            f"Removed the version of Werk {found_werk_path.destination}, "
            "it gets the version of the release it ships with.\n"
        )

    if pick.returncode:
        # Exit with the result of the pick. This may be a merge conflict, so
        # other tools may need to know about this.
        sys.exit(pick.returncode)

    # Commit
    if found_werk_path is not None:
        # This allows for picking regular commits as well
        if not no_commit:
            subprocess.run(["git", "add", found_werk_path.destination.name], check=True)
            subprocess.run(["git", "commit", "--no-edit", "--amend"], check=True)
        else:
            sys.stdout.write("We don't commit yet. Here is the status:\n")
            sys.stdout.write(f"Please commit with git commit -C '{commit_id}'\n\n")
            subprocess.run(["git", "status"], check=True)


def main_preview(ctx: Context, args: argparse.Namespace) -> None:
    werk_path = werk_path_by_id(WerkId(args.id))
    werk = ctx.flavor.load_werk(
        file_content=Path(werk_path).read_text(encoding="utf-8"),
        file_name=werk_path.name,
    )

    def meta_data() -> Iterator[str]:
        for item, value in werk.to_json_dict().items():
            if item in {"title", "description"}:
                continue
            yield f"<dt>{item}<dt><dd>{value}</dd>"

    definition_list = "\n".join(meta_data())
    sys.stdout.write(
        f'<!DOCTYPE html><html lang="en" style="font-family:sans-serif;">'
        "<head>"
        f"<title>Preview of Werk {args.id}</title>"
        "</head>"
        f'<body style="background-color:#ccc; max-width:1600px; padding: 10px; margin:auto;">'
        f"<h1>{werk.title}</h1>"
        f'<div style="background-color:#fff; padding: 10px;">{werk.description}</div>'
        f"<dl>{definition_list}</dl>"
        "</body>"
        "</html>\n"
    )


def get_werk_file_version() -> WerkVersion:
    """
    as long as there is a single markdown file,
    we assume we should create and pick markdown Werks.
    Only a folder with nothing but v1 Werks keeps creating v1 Werks: a folder
    without Werks, e.g. with nothing but its config, starts with markdown.
    """
    names = [path.name for path in Path(".").iterdir()]
    if any(name.endswith(".md") and name.removesuffix(".md").isdigit() for name in names):
        return "markdown"
    if any(name.isdigit() for name in names):
        return "v1"
    return "markdown"


def get_werk_filename(werk_id: WerkId, werk_version: WerkVersion) -> Path:
    return Path(f"{werk_id.id}.md" if werk_version == "markdown" else str(werk_id.id))


#                    _
#    _ __ ___   __ _(_)_ __
#   | '_ ` _ \ / _` | | '_ \
#   | | | | | | (_| | | | | |
#   |_| |_| |_|\__,_|_|_| |_|
#


def main(argv: Sequence[str] | None = None) -> None:
    try:
        goto_werksdir()
        ctx = load_context()
        main_args = parse_arguments(argv or sys.argv[1:], ctx)
        main_args.func(ctx, main_args)
    except OSError as e:
        # ignore BrokenPipeError: [Errno 32] Broken pipe
        if e.errno != errno.EPIPE:
            raise
