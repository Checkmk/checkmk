#!/usr/bin/env python3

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
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from rich import traceback
from rich.console import Console

# Not implemented yet:
# - check version consistency
# - handle deleted/removed files
# - watch changes
# - infect -> heal contextmanager


# mind the order
PATH_MAPPINGS: Mapping[str, Mapping[str, Mapping[str, Sequence[str]]]] = {
    "master": {
        "system": {
            "lib/python3.13/site-packages": [
                "non-free/packages/cmk-bakery",
                "non-free/packages/cmk-core-helpers",
                "non-free/packages/cmk-dcd",
                "non-free/packages/cmk-licensing-nonfree",
                "non-free/packages/cmk-liveproxyd",
                "non-free/packages/cmk-mcp",
                "non-free/packages/cmk-mknotifyd",
                "non-free/packages/cmk-notification-plugins-nonfree",
                "non-free/packages/cmk-robotmk",
                "packages/cmk-plugins",
            ],
            "lib/python3.13/site-packages/cmk/plugins/checkmk/bakery/custom_files.py": [
                "cmk/gui/plugins/legacy_bakery_rulesets/custom_files.py",
            ],
            "lib/python3.13/site-packages/cmk": [
                "cmk",
            ],
        },
        "mkp": {
            "local/lib/python3/cmk/plugins": [
                # "cmk/gui/plugins",
                "cmk/plugins",
                "packages/cmk-plugins/cmk/plugins",
            ],
        },
    },
    "2.5.0": {
        "system": {
            "lib/python3.13/site-packages": [
                "non-free/packages/cmk-core-helpers",
                "non-free/packages/cmk-mknotifyd",
                "packages/cmk-agent-receiver",
                "packages/cmk-ccc",
                "packages/cmk-check-engine",
                "packages/cmk-crypto",
                "packages/cmk-ec",
                "packages/cmk-events",
                "packages/cmk-flags",
                "packages/cmk-livestatus-client",
                "packages/cmk-messaging",
                "packages/cmk-mkp-tool",
                "packages/cmk-plugin-apis",
                "packages/cmk-plugins",
                "packages/cmk-relay-protocols",
                "packages/cmk-trace",
                "packages/cmk-werks",
            ],
            "lib/python3.13/site-packages/cmk/plugins/checkmk/bakery/custom_files.py": [
                # "cmk/gui/plugins/legacy_bakery_rulesets/custom_files.py",
            ],
            "share/check_mk/checks": [
                "cmk/base/legacy_checks",
            ],
            "share/check_mk/agents/plugins": [
                "non-free/packages/cmk-update-agent",
            ],
            "lib/python3/cmk": [
                "cmk",
            ],
        },
        "mkp": {
            "local/lib/python3/cmk/plugins": [
                # "cmk/gui/plugins",
                "cmk/plugins",
                "packages/cmk-plugins/cmk/plugins",
            ],
        },
    },
    "2.4.0": {
        "system": {
            "lib/python3.12/site-packages": [
                "non-free/packages/cmk-mknotifyd",
                "packages/cmk-agent-based",
                "packages/cmk-agent-receiver",
                "packages/cmk-ccc",
                "packages/cmk-crypto",
                "packages/cmk-events",
                "packages/cmk-graphing",
                "packages/cmk-messaging",
                "packages/cmk-mkp-tool",
                "packages/cmk-rulesets",
                "packages/cmk-server-side-calls",
                "packages/cmk-trace",
                "packages/cmk-werks",
            ],
            "share/check_mk/agents/plugins": [
                "non-free/cmk-update-agent",
                "agents/plugins",
            ],
            "share/check_mk/checks": [
                "cmk/base/legacy_checks",
            ],
            "lib/python3/cmk": [
                "cmk",
            ],
        },
        "mkp": {
            "local/lib/python3/cmk/plugins": [
                "cmk/gui/plugins",
                "cmk/plugins",
            ],
            "local/lib/python3/cmk/bi": [
                "cmk/bi",
            ],
            "local/lib/python3/cmk/gui/bi": [
                "cmk/gui/bi",
            ],
        },
    },
}
EXCLUDE_TOPLEVEL = (
    ".claude",
    ".github",
    ".ide",
    # "agents",
    "bazel",
    "bin",
    "buildscripts",
    "doc",
    "omd",
    "scripts",
    "tests",
)
EXCLUDE_NAMES = (
    "azure",
    "cce",
    "cloud",
    "cme",
    "cme.py",
    "cmk-update-config.py",
    "cse",
    "custom_query_metric_backend",
    "example_multisite.py",
    "example_singlesite.py",
    "example_api.py",
    "otel_collector",
    "post-rename-site.py",
    "pro",
    "relay_fetcher_trigger",
    "robotmk_test_lib",
    "testlib",
    "tests",
    "ultimate",
    "ultimatemt",
)
EXCLUDE_MATCHES = (
    "cmk-core-helpers/fetcher.py",
    "cmk-mknotifyd/mknotifyd.py",
    "cmk-shared-typing/source",
    "cmk-shared-typing/utils",
    "cmk/utils/urls.py",
    "non-free/packages/cmc",
    "non-free/packages/cmk-mcp/cmk/gui/mcp",
    "non-free/packages/cmk-mcp/cmk/mcp",
    "non-free/packages/cmk-metric-backend",
    "non-free/packages/cmk-multi-tenancy",
    "non-free/packages/cmk-notification-plugins-nonfree",
    "non-free/packages/cmk-plugins-nonfree",
    "non-free/packages/cmk-relay-engine",
    "non-free/packages/cmk-network-flow",
    "openapi/spec",
    "scripts/test_",
    "search/engines",
)
STYLE_PATH = "orchid1"
STYLE_SKIPPED = "grey50 italic"


def parse_arguments(args: Sequence[str]) -> Args:
    """parse command line arguments and return argument object"""
    parser = ArgumentParser()
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--info", action="store_true")
    parser.add_argument("--mkp", action="store_true")
    parser.add_argument("--copy", action="store_true")
    parser.add_argument("--exclude", type=str)
    parser.add_argument("--include", type=Path, nargs="*")
    parser.add_argument("target_dir", type=Path)
    parser.add_argument("site", type=str, nargs="?")
    return parser.parse_args(args)


def runtime_config(
    cli_args: Args,
) -> tuple[Path, Path, Mapping[str, Sequence[str]], str]:
    """Resolve and report the checkout/deploy paths and path mapping for this run"""
    checkout_root = checkout_toplevel()
    system_root = cli_args.target_dir
    deploy_target_commit_id = (system_root / "share/doc/COMMIT").read_text().strip()

    site_root = (
        site
        if (site := Path(cli_args.site or guess_site())).is_absolute()
        else Path("/omd/sites") / site
    )
    deploy_root = site_root if cli_args.mkp else system_root
    ancestor = current_ancestor()
    merge_base = local_merge_base(f"origin/{ancestor}")
    # changed_files = modified_files(merge_base)

    path_mapping = PATH_MAPPINGS[ancestor]["mkp" if cli_args.mkp else "system"]

    rich_print(f"COMMIT in site:   {rich_str(commit_details(deploy_target_commit_id))}")
    rich_print(f"local merge base: {rich_str(commit_details(merge_base))}")
    rich_print(f"Files get deployed to {deploy_root}")
    rich_print(f"You are on a [bold italic]'{ancestor}'[/]ish branch")
    return checkout_root, deploy_root, path_mapping, deploy_target_commit_id


def infect(cli_args: Args) -> None:
    """Collect and display information about the checkout in $PWD and infect
    the provided site"""
    checkout_root, deploy_root, path_mapping, deploy_target_commit_id = runtime_config(cli_args)
    changed_files = modified_files(deploy_target_commit_id)
    if not have_permissions(deploy_root):
        rich_print(
            f"[bold red]You do not have permissions to even read [{STYLE_PATH}]{deploy_root}[/][/]"
        )
        grant_permissions(deploy_root)

    rich_print("Following files have modifications:")
    for path, modification, reason in deploy_candidates(cli_args, checkout_root, changed_files):
        if reason:
            rich_print(f"  - [{STYLE_SKIPPED}]{modification} {path}[/] ({reason})")
            continue

        rich_print(f"  - [{STYLE_PATH}]{modification} {path}[/]")
        target_path = deploy_path(path, deploy_root, path_mapping)
        if not cli_args.info:
            infect_path(
                checkout_root / path,
                target_path,
                modification,
                mkp_mode=cli_args.mkp,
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


def skip_reason(path: Path, supplied_paths: set[Path], excludes: str) -> str:  # noqa: PLR0911 Too many return statements
    """Return a human-readable reason to skip a path, or "" if it should be deployed"""
    # ignore top level files for now
    # FIXME(frans): add --ignore
    if not (path.suffix == ".py" or "libexec" in path.parts):
        return "no Python file"
    if supplied_paths and (path not in supplied_paths):
        return "ignored via CLI args"
    if excludes and re.match(excludes, path.as_posix()):
        return "ignored via --excludes"
    if any(path.is_relative_to(p) for p in EXCLUDE_TOPLEVEL):
        return "non-deploy"
    if any(p in path.parts for p in EXCLUDE_NAMES):
        return "non-deploy"
    if any(p in path.as_posix() for p in EXCLUDE_MATCHES):
        return "non-deploy"

    if path.is_relative_to("tests/"):
        return "test file"
    # ignore top level files for now
    # FIXME(frans): add --ignore
    if path.parent == Path():
        return "stray top level file"
    return ""


def deploy_path(path: Path, deploy_root: Path, path_mapping: Mapping[str, Sequence[str]]) -> Path:
    """Map a checkout-relative path to its deploy target path"""
    for deploy_base, prefixes in path_mapping.items():
        for prefix in map(Path, prefixes):
            prefix_parts = prefix.parts
            if path.parts[0 : len(prefix_parts)] == prefix_parts:
                mapped = Path(deploy_root / deploy_base / Path(*path.parts[len(prefix_parts) :]))
                if prefix_parts == ("cmk", "base", "legacy_checks"):
                    mapped = mapped.parent / mapped.stem
                return mapped
    raise RuntimeError(f"Could not find a deploy base for {path}")


def test_deploy_path(cli_args: Args) -> None:
    """Sanity check that every tracked Python file maps to an existing deploy path"""
    _checkout_root, deploy_root, path_mapping, _deploy_target_commit_id = runtime_config(cli_args)

    for path in map(Path, cmd_run("git ls-files")):
        if skip_reason(path, set(), cli_args.exclude) or path.name == "__init__.py":
            continue
        target_path = deploy_path(path, deploy_root, path_mapping)
        assert target_path.exists(), f"{path} => {target_path}"


def current_ancestor() -> str:
    """Guess the closest upstream branch this checkout is based on"""
    return sorted(
        (int(cmd_run(f"git rev-list --max-count=1000 --count HEAD...origin/{b}")[0]), b)
        for b in ("master", "2.5.0", "2.4.0", "2.3.0", "2.2.0")
    )[0][1]


def deploy_candidates(
    cli_args: Args, checkout_root: Path, changed_files: Mapping[Path, str]
) -> Sequence[tuple[Path, str, str]]:
    """Return sorted (path, modification, skip-reason) triples, expanded by package companions
    in --mkp mode"""
    supplied_paths = set(cli_args.include or ())
    candidates = {
        path: (modification, skip_reason(path, supplied_paths, cli_args.exclude))
        for path, modification in changed_files.items()
    }
    if cli_args.mkp:
        deployed = [path for path, (_, reason) in candidates.items() if not reason]
        for path in package_companions(checkout_root, deployed):
            # companions bypass --include, but not the structural excludes
            modification = candidates.get(path, ("p", ""))[0]
            candidates[path] = (modification, skip_reason(path, set(), cli_args.exclude))
    return sorted((path, mod, reason) for path, (mod, reason) in candidates.items())


def package_companions(checkout_root: Path, paths: Iterable[Path]) -> Iterator[Path]:
    """Yield all tracked files inside package directories (those containing an __init__.py)
    holding one of @paths, including subdirectories"""
    roots = {p.parent for p in paths if (checkout_root / p.parent / "__init__.py").is_file()}
    return (
        path
        for path in map(Path, cmd_run("git ls-files"))
        if any(path.is_relative_to(root) for root in roots)
    )


def modified_files(reference_branch: str) -> Mapping[Path, str]:
    """Return a mapping of changed files to their (lower-cased) git status"""
    return {
        Path(path): status.lower()
        for cmd in (
            "git diff --name-status",
            "git diff --cached --name-status",
            # must be last, since 'A' for 'added' should stay 'A'
            f"git diff --name-status '{reference_branch}' HEAD",
        )
        for line in cmd_run(cmd)
        for status, path in (line.split(maxsplit=1),)
    }


def guess_deploy_root() -> Path:
    """Return the default OMD version deploy root"""
    return Path("/omd/versions/default")


def guess_site() -> str:
    """Returns the current Checkmk site name from $SITE or a local `.site` file"""
    if site := os.environ.get("SITE"):
        return site
    with suppress(FileNotFoundError):
        return Path(".site").read_text().strip()
    """
    cur = Path.cwd().resolve()
    while True:
        f = cur / ".site"
        if f.is_file():
            return f.read_text().strip()
        if cur.parent == cur:
            break
        cur = cur.parent
    out = subprocess.run(["omd", "sites", "--bare"], capture_output=True, text=True, check=True).stdout
    sites = [s for s in out.splitlines() if s.strip()]
    if len(sites) != 1:
        raise SystemExit(f"Ambiguous or no site: {sites}")
    return sites[0].strip()
    """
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
        raise RuntimeError(
            f"Could not get details for commit {commitish}, need to fetch it first?"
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


def rich_print(*args: None | str) -> None:
    """Does what you'd expect from print()"""
    console.print(*args)


def main(args: None | Sequence[str] = None) -> int:
    """See main docstring"""
    traceback.install()
    cli_args = parse_arguments(args or sys.argv[1:])
    # setup_logging(log(), level=cli_args.log_level, show_name=20, show_funcname=30)

    with suppress(KeyboardInterrupt):
        if cli_args.test:
            test_deploy_path(cli_args)
        else:
            infect(cli_args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
