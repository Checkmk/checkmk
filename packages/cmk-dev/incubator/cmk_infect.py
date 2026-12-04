#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Find locally changed files and 'infect' a given 'version' directory by
hardlinking those changed files, making it 100% in sync with the local state
in 0s.
Caveat: this will _not_ run any code generation targets and may interfere
        with cmk-dev-deploy, cmk-dev-serve, f12 and any other approaches

sudo setfacl -R -m u:${USER}:rwX /omd/sites/v250
sudo setfacl -R -d -m u:${USER}:rwX /omd/sites/v250
sudo setfacl -R -m u:v250:wrX /omd/sites/v250
sudo setfacl -R -d -m u:v250:wrX /omd/sites/v250
"""
# ruff: noqa: S603 `subprocess` call: check for execution of untrusted input

import getpass
import os
import re
import shlex
import shutil
import subprocess
import sys
from argparse import ArgumentParser
from argparse import Namespace as Args
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from itertools import chain
from pathlib import Path

from rich import traceback
from rich.console import Console

# Not implemented yet:
# - handle deleted/removed files
# - watch changes
# - infect -> heal contextmanager


# source prefix (directory or file) -> path relative to an installed version, checked first
SPECIAL_PATHS: Mapping[str, str] = {
    "cmk/gui/plugins/legacy_bakery_rulesets/custom_files.py": (
        "{site_packages}/cmk/plugins/checkmk/bakery/custom_files.py"
    ),
    "cmk/base/legacy_checks": "share/check_mk/checks",
    "notifications": "share/check_mk/notifications",
    "packages/cmk-notification-plugins/notifications": "share/check_mk/notifications",
    "agents/plugins": "share/check_mk/agents/plugins",
    "non-free/cmk-update-agent/cmk_update_agent.py": (
        "share/check_mk/agents/plugins/cmk_update_agent.py"
    ),
    "non-free/packages/cmk-update-agent/cmk_update_agent.py": (
        "share/check_mk/agents/plugins/cmk_update_agent.py"
    ),
}
STEM_ONLY = {"cmk/base/legacy_checks", "packages/cmk-notification-plugins/notifications"}
PACKAGE_DIRS = {"packages", "non-free/packages"}
# Where --mkp may put a file, relative to the site's local/ (besides a directory local/
# already has): Python goes anywhere below lib/python3 - the site's sitecustomize puts it
# first on sys.path and `cmk` is a namespace package, so a package copied there whole (see
# package_companions) hides the installed one; other files only into the mkp tool's parts
# (cmk.mkp_tool.PathConfig).
MKP_PYTHON = "lib/python3"
MKP_PARTS = (
    "share/check_mk/agents",
    "share/check_mk/alert_handlers",
    "share/check_mk/checkman",
    "share/check_mk/checks",
    "share/check_mk/inventory",
    "share/check_mk/locale",
    "share/check_mk/notifications",
    "share/check_mk/pnp-templates",
    "share/check_mk/web",
)
EXCLUDE_TOPLEVEL = (
    ".claude",
    ".github",
    ".ide",
    ".werks",
    # "agents",
    "bazel",
    "bin",
    "buildscripts",
    "doc",
    "omd",
    "scripts",
    "tests",
)
# edition and optional packages are left to the "not in target" check
EXCLUDE_NAMES = (
    ".f12",
    "BUILD",
    "OWNERS",
    "README",
    "cmk-update-config.py",
    "example_api.py",
    "example_multisite.py",
    "example_singlesite.py",
    "post-rename-site.py",
    "robotmk_test_lib",
    "testlib",
    "tests",
)
EXCLUDE_MATCHES = (
    "cmk-core-helpers/cmk/fetcher_helper/fetch_ad_hoc.py",
    "cmk-core-helpers/fetcher.py",
    "cmk-maps/cmk/maps/backend/server/cmk-maps-server.py",
    "cmk-mknotifyd/mknotifyd.py",
    "cmk-werks/cmk/werk_ids_server",
    "cmk/utils/urls.py",
    "non-free/packages/cmk-mcp/cmk/gui/mcp",
    "non-free/packages/cmk-mcp/cmk/mcp",
    "non-free/packages/cmk-multi-tenancy",
    "non-free/packages/cmk-telemetry",
    "openapi/spec",
    "scripts/test_",
    "search/engines",
)
NOT_IN_TARGET = "not in target"
CHECK_PATHS_MIN_WIDTH = 40
ANSI_SKIPPED = ("\033[3;90m", "\033[0m")  # italic, grey
STYLE_PATH = "orchid1"
STYLE_SKIPPED = "grey50 italic"


def parse_arguments(args: Sequence[str]) -> Args:
    """parse command line arguments and return argument object"""
    parser = ArgumentParser()
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--check-paths", action="store_true")
    parser.add_argument("--info", action="store_true")
    parser.add_argument("--mkp", action="store_true")
    parser.add_argument("--copy", action="store_true")
    parser.add_argument("--exclude", type=str)
    parser.add_argument("--include", type=Path, nargs="*")
    parser.add_argument("target_dir", type=Path)
    parser.add_argument("site", type=str, nargs="?")
    return parser.parse_args(args)


@dataclass(frozen=True)
class Layout:
    """Where changed files come from and where they go"""

    checkout_root: Path
    version_root: Path
    deploy_root: Path
    mkp: bool


def checked_layout(cli_args: Args) -> Layout:
    """Return the checkout and deploy paths for this run, refuse a target of another version"""
    checkout_root = checkout_toplevel()
    version_root = cli_args.target_dir
    branch_version, _upstream = branch_info(checkout_root)
    if (installed := installed_version(version_root)) != branch_version:
        raise SystemExit(
            f"Checkout {checkout_root} is {branch_version} but {version_root} is {installed}:"
            " refusing to mix them"
        )
    deploy_root = site_root(cli_args.site) if cli_args.mkp else version_root
    return Layout(checkout_root, version_root, deploy_root, cli_args.mkp)


def runtime_config(cli_args: Args) -> tuple[Layout, str]:
    """Resolve and report the checkout and deploy paths for this run, return them together
    with the local merge base"""
    layout = checked_layout(cli_args)
    branch_version, upstream = branch_info(layout.checkout_root)
    deploy_target_commit_id = (layout.version_root / "share/doc/COMMIT").read_text().strip()
    # what you changed is what HEAD and the work tree add to the site's own commit - not to
    # an upstream branch, which may be stale or ahead of the site
    site_details = commit_details(deploy_target_commit_id)  # unknown commit: says to fetch it
    merge_base = local_merge_base(deploy_target_commit_id)

    rich_print(f"COMMIT in site:   {rich_str(site_details)}")
    rich_print(f"local merge base: {rich_str(commit_details(merge_base))}")
    if (skew := commit_skew(deploy_target_commit_id, merge_base))[1]:
        rich_print(
            f"[bold yellow]the site has {skew[1]} commits your checkout does not: your"
            " changes go on top of a newer installation, files you did not touch stay"
            " as installed[/]"
        )
    rich_print(f"Files get deployed to {layout.deploy_root}")
    rich_print(f"You are on a [bold italic]'{upstream}'[/]ish branch ({branch_version})")
    return layout, merge_base


def infect(cli_args: Args) -> None:
    """Collect and display information about the checkout in $PWD and infect
    the provided site"""
    layout, merge_base = runtime_config(cli_args)
    changed_files = modified_files(merge_base)
    if not have_permissions(layout.deploy_root):
        rich_print(
            f"[bold red]You do not have permissions to even read"
            f" [{STYLE_PATH}]{layout.deploy_root}[/][/]"
        )
        if not cli_args.info:
            grant_permissions(layout.deploy_root)

    rich_print("Following files have modifications:")
    for path, modification, target, reason in deploy_candidates(cli_args, layout, changed_files):
        if reason or target is None:
            rich_print(f"  - [{STYLE_SKIPPED}]{modification} {path}[/] ({reason})")
            continue

        rich_print(f"  - [{STYLE_PATH}]{modification} {path}[/]")
        if not cli_args.info:
            infect_path(
                layout.checkout_root / path,
                target,
                modification,
                mkp_mode=layout.mkp,
                copy_mode=cli_args.copy,
            )


def grant_permissions(directory: Path) -> None:
    """Grant the current user and the site user read/write ACLs on `directory` via sudo setfacl.
    sudo setfacl -R    -m u:${USER}:rwX /omd/sites/<SITE>
    sudo setfacl -R -d -m u:${USER}:rwX /omd/sites/<SITE>
    sudo setfacl -R    -m u:<SITE>:rwX /omd/sites/<SITE>
    sudo setfacl -R -d -m u:<SITE>:rwX /omd/sites/<SITE>
    """
    user = getpass.getuser()
    site_user = directory.owner()
    target = directory.as_posix()
    rich_print(
        f"Adjusting ACLs on [{STYLE_PATH}]{target}[/] for "
        f"[bold]{user}[/] and [bold]{site_user}[/] (needs sudo)"
    )
    script = " && ".join(
        f"setfacl -R {default} -m u:{user_}:rwX {target}"
        for user_ in (user, site_user)
        for default in ("", "-d")
    )
    cmd_run(f"sudo sh -c '{script}'")


def have_permissions(directory: Path) -> bool:
    """Returns whether @directory can be fully traversed without permission errors"""

    def reraise(err: OSError) -> None:
        raise err

    with suppress(PermissionError):
        _ = next(directory.walk(on_error=reraise))
        return True
    return False


def infect_path(
    source: Path,
    target: Path,
    modification: str,
    *,
    mkp_mode: bool,
    copy_mode: bool,
) -> None:
    """Hardlink (or copy) a single changed file into the deploy target"""
    assert any(m in modification for m in "admp")

    if "d" in modification:
        if not target.exists():
            return
        raise RuntimeError("d not supported")

    assert source.is_file()
    with suppress(FileNotFoundError):
        if target.samefile(source):
            return

    target.parent.mkdir(parents=True, exist_ok=True)

    if mkp_mode:
        rich_print(f"  {source} -> {target} (mkp)")
    else:
        backup_path = with_extra_suffix(target, ".uninfected")
        if "a" in modification:
            assert not backup_path.exists(), f"{backup_path=} should not exist for added files"
        else:
            assert target.exists(), f"{target} does not exist"
            assert target.is_file()
            if not backup_path.exists():
                assert target.stat().st_nlink == 1
                target.rename(backup_path)
        rich_print(f"  {source} -> {target} {backup_path}")

    with suppress(FileNotFoundError):
        # should not exist, but might be leftover
        target.unlink()

    if copy_mode:
        shutil.copyfile(source, target)
        assert target.stat().st_nlink == 1
    else:
        target.hardlink_to(source)
        assert source.stat().st_nlink >= 2  # noqa: PLR2004 Magic value


def skip_reason(path: Path, supplied_paths: set[Path], excludes: str) -> str:
    """Return a human-readable reason to skip a path, or "" if it should be deployed"""
    if not (
        path.suffix == ".py"
        or "libexec" in path.parts
        or any(path.is_relative_to(p) for p in SPECIAL_PATHS)
    ):
        return "no Python file"
    if supplied_paths and (path not in supplied_paths):
        return "ignored via CLI args"
    if excludes and re.match(excludes, path.as_posix()):
        return "ignored via --excludes"
    if (
        any(path.is_relative_to(p) for p in EXCLUDE_TOPLEVEL)
        or any(p in path.parts for p in EXCLUDE_NAMES)
        or any(p in path.as_posix() for p in EXCLUDE_MATCHES)
    ):
        return "non-deploy"
    return ""


def target_reason(target: Path | None, layout: Layout) -> str:
    """Return why @target can't be written, or "" if it can"""
    return (
        "no deploy mapping"
        if target is None
        else ""
        if readable_dir(target.parent)
        or (
            layout.mkp
            and any(
                target.is_relative_to(layout.deploy_root / "local" / p)
                for p in (MKP_PYTHON, *MKP_PARTS)
            )
        )
        else "neither in the site's local/ nor in an mkp part"
        if layout.mkp
        else NOT_IN_TARGET
    )


def readable_dir(path: Path) -> bool:
    """Return whether @path is a directory, False if we may not look (--info without ACLs)"""
    with suppress(PermissionError):
        return path.is_dir()
    return False


def deploy_target(path: Path, layout: Layout) -> Path | None:
    """Return the absolute path @path gets deployed to, None if it has no mapping"""
    return (
        None
        if (relative := version_path(path, layout.checkout_root, layout.version_root)) is None
        else layout.deploy_root
        / "local"
        / re.sub(r"^lib/python3\.\d+/site-packages(?=/)", "lib/python3", relative.as_posix())
        if layout.mkp
        else layout.version_root / relative
    )


def version_path(path: Path, checkout_root: Path, version_root: Path) -> Path | None:
    """Return where @path goes relative to an installed version, None if nowhere"""
    site_packages = site_packages_dir(version_root)
    return next(
        (
            mapped.parent / mapped.stem if prefix in STEM_ONLY else mapped
            for prefix, target in SPECIAL_PATHS.items()
            if path.is_relative_to(prefix)
            for mapped in (
                Path(target.format(site_packages=site_packages)) / path.relative_to(prefix),
            )
        ),
        python_path(path, checkout_root, version_root),
    )


def python_path(path: Path, checkout_root: Path, version_root: Path) -> Path | None:
    """Return where Python module @path goes relative to an installed version, None if it is
    no module: the repo's own cmk/ goes to lib/python3 on 2.4/2.5, packages and everything
    from 3.0 on to site-packages"""
    root = package_root(path, checkout_root)
    module = path.relative_to(root)
    legacy = root == Path() and (version_root / "lib/python3/cmk").is_dir()
    return (
        (Path("lib/python3") if legacy else site_packages_dir(version_root)) / module
        if module.parts[:1] == ("cmk",)
        else None
    )


def package_root(path: Path, checkout_root: Path) -> Path:
    """Return the package directory holding @path (packages/<x> or non-free/packages/<x>
    with a cmk/ directory), the checkout root otherwise"""
    return next(
        (
            root
            for n in (2, 3)
            if len(path.parts) > n
            for root in (Path(*path.parts[:n]),)
            if root.parent.as_posix() in PACKAGE_DIRS and (checkout_root / root / "cmk").is_dir()
        ),
        Path(),
    )


@cache
def site_packages_dir(version_root: Path) -> Path:
    """Return the site-packages directory relative to @version_root"""
    return next(version_root.glob("lib/python3.*/site-packages")).relative_to(version_root)


def test_deploy_path(cli_args: Args) -> int:
    """Check that every deployable tracked file maps to an existing file, report what's
    missing and what's not shipped with the target, return the number of misses"""
    layout, _merge_base = runtime_config(cli_args)
    candidates = deploy_candidates(
        cli_args, layout, {Path(p): "m" for p in cmd_run("git ls-files --full-name")}
    )
    missing = [
        (path, target)
        for path, _, target, reason in candidates
        if not reason and target and path.name != "__init__.py" and not target.exists()
    ]
    for path, target in missing:
        rich_print(f"  - [{STYLE_PATH}]{path}[/] => {target}")
    not_shipped = Counter(
        Path(*path.parts[:3]).as_posix()
        for path, *_, reason in candidates
        if reason == NOT_IN_TARGET
    )
    rich_print(f"{NOT_IN_TARGET}: {dict(sorted(not_shipped.items()))}")
    rich_print(f"{len(candidates)} files, {len(missing)} missing in {layout.deploy_root}")
    return len(missing)


def check_paths(cli_args: Args) -> None:
    """Print each tracked and untracked file with its path relative to the version and to the
    site's local/, or why it doesn't go there"""
    layout = checked_layout(cli_args)
    version = replace(layout, deploy_root=layout.version_root, mkp=False)
    site = replace(layout, deploy_root=site_root(cli_args.site), mkp=True)
    files = (
        *cmd_run("git ls-files --full-name"),
        *cmd_run("git ls-files --others --exclude-standard --full-name"),
    )
    width = max(CHECK_PATHS_MIN_WIDTH, (shutil.get_terminal_size().columns - 6) // 3)
    style = ANSI_SKIPPED if sys.stdout.isatty() else ("", "")
    header = (
        ("checkout", False),
        (f"{layout.version_root}", False),
        (f"{site.deploy_root}/local", False),
    )
    rows = (
        (
            (path.as_posix(), False),
            relative_target(path, version, version.version_root, cli_args.exclude),
            relative_target(path, site, site.deploy_root / "local", cli_args.exclude),
        )
        for path in sorted(map(Path, files))
        if not any(path.is_relative_to(p) for p in EXCLUDE_TOPLEVEL)
    )
    sys.stdout.writelines(
        chain(
            (table_row(header, width, style), "─┼─".join(("─" * width,) * len(header)) + "\n"),
            (table_row(row, width, style) for row in rows),
        )
    )


def table_row(cells: Sequence[tuple[str, bool]], width: int, style: tuple[str, str]) -> str:
    """Return @cells (text, is-a-reason) as one line of fixed-width columns divided by '│',
    reasons cut at the end and wrapped in @style, paths cut in the middle"""
    return (
        " │ ".join(
            f"{style[0]}{text[:width]}{style[1]}{' ' * (width - len(text[:width]))}"
            if is_reason
            else shortened(text, width).ljust(width)
            for text, is_reason in cells
        ).rstrip()
        + "\n"
    )


def shortened(path: str, width: int) -> str:
    """Return @path cut in the middle to fit @width, on component boundaries if possible
    >>> shortened("very/deep/and/long/path", 18)
    'very/.../long/path'
    >>> shortened("short", 18)
    'short'
    >>> shortened("a/" + "x" * 30, 10)
    '...xxxxxxx'
    """
    parts = path.split("/")
    return (
        path
        if len(path) <= width
        else next(
            (
                candidate
                for i in range(2, len(parts))
                if len(candidate := f"{parts[0]}/.../{'/'.join(parts[i:])}") <= width
            ),
            "..." + path[-(width - 3) :],
        )
    )


def relative_target(path: Path, layout: Layout, root: Path, excludes: str) -> tuple[str, bool]:
    """Return where @path gets deployed relative to @root, or why it doesn't, plus whether
    it's the latter"""
    target = (
        None if (structural := skip_reason(path, set(), excludes)) else deploy_target(path, layout)
    )
    reason = structural or target_reason(target, layout)
    return (
        (reason, True) if reason or target is None else (target.relative_to(root).as_posix(), False)
    )


def branch_info(checkout_root: Path) -> tuple[str, str]:
    """Return the checkout's BRANCH_VERSION from defines.make and its upstream branch"""
    defines = dict(
        re.findall(
            r"^(\w+)\s*:=[ \t]*(\S*)", (checkout_root / "defines.make").read_text(), re.MULTILINE
        )
    )
    version = defines["BRANCH_VERSION"]
    is_branch = defines.get("BRANCH_NAME_IS_BRANCH_VERSION") == "yes"
    return version, f"origin/{version if is_branch else 'master'}"


def installed_version(version_root: Path) -> str:
    """Return the branch version of an installed version, e.g. 3.0.0 for
    /omd/versions/default -> 3.0.0-2026.10.19.pro, 2.4.0 for 2.4.0p12.cee"""
    return (
        m.group()
        if (m := re.match(r"\d+\.\d+\.\d+", name := version_root.resolve().name))
        else name
    )


def deploy_candidates(
    cli_args: Args, layout: Layout, changed_files: Mapping[Path, str]
) -> Sequence[tuple[Path, str, Path | None, str]]:
    """Return sorted (path, modification, target, skip-reason) tuples, expanded by package
    companions in --mkp mode"""
    supplied_paths = set(cli_args.include or ())
    candidates = {
        path: (modification, skip_reason(path, supplied_paths, cli_args.exclude))
        for path, modification in changed_files.items()
    }
    if layout.mkp:
        deployed = [path for path, (_, reason) in candidates.items() if not reason]
        for path in package_companions(layout.checkout_root, deployed):
            # companions bypass --include, but not the structural excludes
            modification = candidates.get(path, ("p", ""))[0]
            candidates[path] = (modification, skip_reason(path, set(), cli_args.exclude))
    return sorted(
        (path, modification, target, reason or target_reason(target, layout))
        for path, (modification, reason) in candidates.items()
        for target in (None if reason else deploy_target(path, layout),)
    )


def package_companions(checkout_root: Path, paths: Iterable[Path]) -> Iterator[Path]:
    """Yield all tracked files inside package directories (those containing an __init__.py)
    holding one of @paths, including subdirectories"""
    roots = {p.parent for p in paths if (checkout_root / p.parent / "__init__.py").is_file()}
    return (
        path
        for path in map(Path, cmd_run("git ls-files --full-name"))
        if any(path.is_relative_to(root) for root in roots)
    )


def modified_files(reference: str) -> Mapping[Path, str]:
    """Return a mapping of files changed in the work tree since @reference (untracked ones
    included) to their (lower-cased) git status"""
    return {
        **{
            Path(path): "a"
            for path in cmd_run("git ls-files --others --exclude-standard --full-name")
        },
        **{
            Path(path): status.lower()
            for line in cmd_run(f"git diff --no-renames --name-status '{reference}'")
            for status, path in (line.split(maxsplit=1),)
        },
    }


def commit_skew(site_commit: str, merge_base: str) -> tuple[int, int]:
    """Return how many commits @site_commit is behind and ahead of @merge_base"""
    behind, ahead = cmd_run(f"git rev-list --left-right --count {merge_base}...{site_commit}")[
        0
    ].split()
    return int(behind), int(ahead)


def site_root(site: str | None) -> Path:
    """Return the site directory for a site name or path, guessed if not given"""
    return path if (path := Path(site or guess_site())).is_absolute() else Path("/omd/sites") / path


def guess_site() -> str:
    """Returns the current Checkmk site name from $SITE or a local `.site` file"""
    if site := os.environ.get("SITE"):
        return site
    with suppress(FileNotFoundError):
        return Path(".site").read_text().strip()
    raise SystemExit("Could not determine site: set $SITE or create a .site file")


def with_extra_suffix(path: Path, suffix: str) -> Path:
    """Insert an extra suffix before the file's existing extension"""
    return path.parent / f"{path.stem}{suffix}{path.suffix}"


def checkout_toplevel() -> Path:
    """Returns the checkout toplevel"""
    return Path(cmd_run("git rev-parse --show-toplevel")[0])


def local_merge_base(commitish: str) -> str:
    """Local merge base"""
    return cmd_run(f"git merge-base HEAD {commitish}")[0]


def rich_str(details: tuple[str, datetime, str]) -> str:
    """Renders a nice rich string representation for the results of commit_details()"""
    commit_id, date, subject = details
    return (
        f"[bold {STYLE_PATH}]{commit_id[:12]}[/] "
        f"[{STYLE_SKIPPED}]{date:%Y-%m-%d %H:%M}[/] "
        f"{subject}"
    )


def commit_details(commitish: str) -> tuple[str, datetime, str]:
    """Return commit id, date and subject for the given commit-ish"""
    try:
        commit_id, raw_date, commit_msg = cmd_run(
            f"git log -1 --format='%H  %ad  %s' --date=iso-strict {commitish}"
        )[0].split(maxsplit=2)
        return commit_id, datetime.fromisoformat(raw_date), commit_msg
    except subprocess.CalledProcessError:
        raise SystemExit(
            f"Commit {commitish} is not in this checkout: fetch it (e.g. `git fetch origin`)"
            " and try again"
        ) from None


def cmd_run(cmd: str | Sequence[str], *, check: bool = True) -> Sequence[str]:
    """Run a command, return stdout lines, explode when it fails"""
    return subprocess.run(
        shlex.split(cmd) if isinstance(cmd, str) else cmd,
        capture_output=True,
        text=True,
        check=check,
    ).stdout.splitlines()


console = Console()


def rich_print(*args: str | None) -> None:
    """Does what you'd expect from print()"""
    console.print(*args)


def main(args: Sequence[str] | None = None) -> int:
    """See main docstring"""
    traceback.install()
    cli_args = parse_arguments(sys.argv[1:] if args is None else args)
    # setup_logging(log(), level=cli_args.log_level, show_name=20, show_funcname=30)

    with suppress(KeyboardInterrupt):
        if cli_args.test:
            return 1 if test_deploy_path(cli_args) else 0
        if cli_args.check_paths:
            check_paths(cli_args)
            return 0
        infect(cli_args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
