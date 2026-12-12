#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="arg-type"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="index"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="operator"
# mypy: disable-error-code="var-annotated"

"""cmk-check-plugins - runs the agent-based plugins of a Checkmk checkout (2.4.0, 2.5.0,
master) against stored SNMP walks and agent outputs: parse, discover, check, inventorize.
"""

import cProfile
import inspect
import json
import logging
import pstats
import re
import sys
import tempfile
import time
from argparse import ArgumentParser
from argparse import Namespace as Args
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from contextlib import AbstractContextManager, contextmanager, ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import argcomplete
from rich import traceback
from rich.console import Console
from rich.status import Status
from trickkiste.logging_helper import apply_common_logging_cli_args, setup_logging

try:
    import cmk.utils.paths  # type: ignore[import-not-found, unused-ignore]
    from cmk.agent_based.v1.value_store import set_value_store_manager  # type: ignore[import-not-found, unused-ignore]
    from cmk.agent_based.v2 import IgnoreResultsError  # type: ignore[import-not-found, unused-ignore]
    from cmk.base import config  # type: ignore[import-not-found, unused-ignore]

    try:  # master
        from cmk.agent_based.internal import evaluate_snmp_detection  # type: ignore[import-not-found, unused-ignore]
        from cmk.checkengine.plugin_backend import load_all_plugins  # type: ignore[import-not-found, unused-ignore]
        from cmk.checkengine.snmp_backends.stored_walk import StoredWalkSNMPBackend  # type: ignore[import-not-found, unused-ignore]
        from cmk.checkengine.snmplib import (  # type: ignore[import-not-found, unused-ignore]
            BackendSNMPTree,
            ensure_str,
            get_snmp_table,
            SNMPBackendEnum,
            SNMPHostConfig,
            SNMPVersion,
        )
    except ModuleNotFoundError:  # 2.5.0, 2.4.0
        from cmk.fetchers._snmpscan import _evaluate_snmp_detection as evaluate_snmp_detection  # type: ignore[import-not-found, no-redef, unused-ignore]
        from cmk.fetchers.snmp_backend import StoredWalkSNMPBackend  # type: ignore[import-not-found, no-redef, unused-ignore]
        from cmk.snmplib import (  # type: ignore[import-not-found, no-redef, unused-ignore]
            BackendSNMPTree,
            ensure_str,
            get_snmp_table,
            SNMPBackendEnum,
            SNMPHostConfig,
            SNMPVersion,
        )

        load_all_plugins = None  # type: ignore[assignment, unused-ignore]
    try:  # 2.4.0
        from cmk.base.api.agent_based.register import get_previously_loaded_plugins  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        get_previously_loaded_plugins = None

except ModuleNotFoundError as exc:
    print(
        f"Could not load Checkmk modules ({exc}). You need to run me inside a check_mk checkout",
        file=sys.stderr,
    )
    raise SystemExit(1) from None

# Checkmk objects differ between versions, so they're not typed in detail
Plugin = Any
Backend = Any
StringTable = Sequence[Sequence[str]]

RESULTS_FILE = Path("results.json")
MOCKED_TIME = 1_800_000_000  # fixed, so results of two runs compare
RATE_INTERVAL = 60
OPTION = re.compile(r"([^(]*?)\((.*)\)")

BROKEN_WALKS = {
    # broken syntax
    "switch-alcatel-6900-X20-AOS-8-4-1-233-R02",
    "SUP-969-hr_mem-2",
    # IndexError: list index out of range: return [rowinfo[0]]
    "usv-rittal-cs121",
    "usv-piller",
    "usv-kellser",
    "usv-generex",
    "usv-masterguard-4",
    # redacted IP addresses
    "wagner-titanus-prosens",
    "fcswitch-brocade-9",
    "raritan-px2-dominian",
    "pdu-raritan-2",
    "pdu-raritan-1",
    "firewall-checkpoint-10",
}

console = Console()


def parse_arguments(args: Sequence[str]) -> Args:
    """parse command line arguments and return argument object"""
    parser = ArgumentParser("cmk-check-plugins", description=__doc__)
    parser.add_argument(
        "--snmp-walks", type=Path, nargs="*", default=[], help="walk files or directories"
    )
    parser.add_argument(
        "--agent-outputs", type=Path, nargs="*", default=[], help="agent outputs or directories"
    )
    parser.add_argument(
        "--filter-sections", type=str.lower, default="", help="a,b: section name substrings"
    )
    parser.add_argument(
        "--ignore-walks", default="", help="a,b: file names to skip (walks and agent outputs)"
    )
    parser.add_argument(
        "--show-all", "-a", action="store_true", help="also list files a section did not apply to"
    )
    parser.add_argument(
        "--suppress-duration", action="store_true", help="no durations (comparable output)"
    )
    parser.add_argument(
        "--raise-error",
        nargs="?",
        const="",
        type=str.lower,
        help="abort on errors of these types (a,b), on every error without a value",
    )
    parser.add_argument(
        "--ignore-error", default="", type=str.lower, help="a,b: error types not to report"
    )
    parser.add_argument(
        "--error-file",
        nargs="?",
        const=Path("errors.txt"),
        type=Path,
        help="write the paths of failed files (default: errors.txt)",
    )
    parser.add_argument(
        "--profile",
        nargs="?",
        const=Path("profile_stats.prof"),
        type=Path,
        help="write a cProfile dump (default: profile_stats.prof)",
    )
    apply_common_logging_cli_args(parser)
    argcomplete.autocomplete(parser)
    return parser.parse_args(args)


def comma_set(value: str) -> frozenset[str]:
    """
    >>> sorted(comma_set("a,,b"))
    ['a', 'b']
    """
    return frozenset(filter(None, value.split(",")))


@dataclass
class ErrorPolicy:
    """Decides what happens to an exception raised for one (plugin, file) pair"""

    raise_types: frozenset[str] | None
    ignore_types: frozenset[str]
    failed: set[Path] = field(default_factory=set)

    def handle(self, exc: Exception, path: Path) -> str | None:
        """Re-raises @exc if wanted, else the line reporting it (None: ignored)"""
        type_name = type(exc).__name__.lower()
        if type_name in self.ignore_types:
            return None
        self.failed.add(path)
        if self.raise_types is not None and (not self.raise_types or type_name in self.raise_types):
            raise exc
        return f"  - ⚠️  {path.name}: [red bold]{exc!r}[/]"


@dataclass
class ValueStore:
    """What `set_value_store_manager` needs, one store for one service"""

    active_service_interface: MutableMapping[str, object] = field(default_factory=dict)

    def save(self) -> None:
        """Nothing to persist"""


def frozen_time(timestamp: float) -> AbstractContextManager[object]:
    """`time.time()` returns @timestamp"""
    return patch("time.time", return_value=timestamp)


def loaded_plugins() -> tuple[Plugin, Sequence[str]]:
    """All agent-based plugins of the checkout and the errors loading them"""
    if load_all_plugins is not None:  # type: ignore[comparison-overlap, unused-ignore]  # master
        plugins = load_all_plugins(raise_errors=False)
        return plugins, plugins.errors
    if get_previously_loaded_plugins is None:  # type: ignore[unreachable, unused-ignore]  # 2.5.0
        plugins = config.load_all_pluginX(cmk.utils.paths.checks_dir)  # sic, that's its name
        return plugins, plugins.errors
    errors = config.load_all_plugins(  # 2.4.0
        local_checks_dir=cmk.utils.paths.local_checks_dir,
        checks_dir=cmk.utils.paths.checks_dir,
    )
    return get_previously_loaded_plugins(), errors


def selected(plugins: Mapping[Any, Plugin], filters: frozenset[str]) -> Mapping[str, Plugin]:
    """@plugins whose name contains one of @filters (all without filters)"""
    return {
        str(name): plugin
        for name, plugin in plugins.items()
        if not filters or any(f in str(name).lower() for f in filters)
    }


def subscribers(plugins: Mapping[Any, Plugin]) -> Mapping[str, Sequence[Plugin]]:
    """Plugins by the parsed sections they subscribe to"""
    result = defaultdict(list)
    for plugin in plugins.values():
        for section in plugin.sections:
            result[str(section)].append(plugin)
    return result


def call_with[T](function: Callable[..., T], **available: object) -> T:
    """Calls @function with those of @available it takes"""
    parameters = inspect.signature(function).parameters
    return function(**{key: value for key, value in available.items() if key in parameters})


def section_kwargs(plugin: Plugin, name: str, parsed: object) -> Mapping[str, object]:
    """`section` for a plugin with one section, `section_<name>` for others (missing: None)"""
    return {
        "section": parsed,
        **{f"section_{section}": None for section in plugin.sections},
        f"section_{name}": parsed,
    }


def input_files(paths: Sequence[Path], ignored: frozenset[str]) -> Sequence[Path]:
    """@paths with directories expanded (one level), without ignored and LIESMICH files"""
    return [
        file
        for path in paths
        for file in (sorted(path.iterdir()) if path.is_dir() else [path])
        if file.is_file() and file.name not in ignored and "LIESMICH" not in file.name
    ]


def decoded(line: bytes) -> str:
    """UTF-8 with latin-1 as fallback, like Checkmk reads agent data"""
    with suppress(UnicodeDecodeError):
        return line.decode()
    return line.decode("latin-1")


def agent_sections(raw: bytes) -> Mapping[str, StringTable]:
    r"""String tables by section name, read like Checkmk does: piggybacked data is skipped,
    repeated sections are concatenated

    >>> agent_sections(b"<<<a:sep(59)>>>\nx;y \n<<<<other>>>>\n<<<a>>>\nz\n<<<<>>>>\n<<<a>>>\nu v")
    {'a': [['x', 'y'], ['u', 'v']]}
    """
    sections: defaultdict[str, list[Sequence[str]]] = defaultdict(list)
    current: list[Sequence[str]] | None = None
    piggyback, separator, strip = False, None, True
    for line in map(decoded, raw.splitlines()):
        marker = line.strip()
        if marker.startswith("<<<<") and marker.endswith(">>>>"):
            piggyback, current = marker != "<<<<>>>>", None
        elif marker.startswith("<<<") and marker.endswith(">>>"):
            name, *elements = marker[3:-3].split(":")
            options = dict(m.groups() for e in elements if (m := OPTION.fullmatch(e)))
            current = None if piggyback or not name else sections[name]
            separator = chr(int(options["sep"])) if "sep" in options else None
            strip = "nostrip" not in options
        elif current is not None and marker:
            current.append((marker if strip else line).split(separator))
    return dict(sections)


def walk_backend(walk: Path, tmp_dir: Path) -> Backend:
    """A stored walk backend reading a UTF-8 copy of @walk"""
    copy = tmp_dir / walk.name
    copy.write_text("\n".join(map(decoded, walk.read_bytes().splitlines())) + "\n")
    settings = {
        "is_ipv6_primary": False,
        "hostname": walk.name,
        "ipaddress": "127.0.0.1",
        "credentials": "",
        "port": 0,
        "bulkwalk_enabled": True,
        "snmp_version": SNMPVersion.V2C,
        "bulk_walk_size_of": 0,
        "timing": {},
        "oid_range_limits": {},
        "snmpv3_contexts": [],
        "character_encoding": None,
        "snmp_backend": SNMPBackendEnum.STORED_WALK,
        "stored_walk_path": tmp_dir,
    }
    return call_with(
        StoredWalkSNMPBackend,
        snmp_config=call_with(SNMPHostConfig, **settings),
        logger=log(),
        path=copy,
    )


def snmp_detected(plugin: Plugin, backend: Backend) -> bool:
    """Whether @backend's walk matches @plugin's detection"""

    def oid_value(oid: str) -> str | None:
        value = backend.get(oid, context="")
        return None if value is None else ensure_str(value, encoding=None)

    return evaluate_snmp_detection(detect_spec=plugin.detect_spec, oid_value_getter=oid_value)


def snmp_string_table(plugin: Plugin, backend: Backend) -> Sequence[StringTable]:
    """What @plugin's trees fetch from @backend"""
    return [
        call_with(
            get_snmp_table,
            section_name=plugin.name,
            tree=BackendSNMPTree.from_frontend(base=tree.base, oids=tree.oids),
            walk_cache={},
            backend=backend,
            log=log().debug,
        )
        for tree in plugin.trees
    ]


def described(parsed: object) -> object:
    """JSON-friendly form of a parsed section"""
    match parsed:
        case dict():
            return {str(key): str(value) for key, value in parsed.items()}
        case list():
            return [str(value).replace(", name=''", "") for value in parsed]
        case _:
            return repr(parsed)


def check_results(plugin: Plugin, sections: Mapping[str, object], item: str | None) -> list[str]:
    """Results of a check run twice, @RATE_INTERVAL apart, so counters have a rate"""

    def run(timestamp: float) -> list[str]:
        with frozen_time(timestamp):
            return sorted(
                map(
                    str,
                    call_with(
                        plugin.check_function,
                        item=item,
                        params=plugin.check_default_parameters,
                        **sections,
                    ),
                )
            )

    with set_value_store_manager(ValueStore(), store_changes=False):
        with suppress(IgnoreResultsError):
            run(MOCKED_TIME - RATE_INTERVAL)
        try:
            return run(MOCKED_TIME)
        except IgnoreResultsError as exc:
            return [f"IgnoreResults: {exc}"]


def checked(plugin: Plugin, sections: Mapping[str, object]) -> Mapping[str, object]:
    """Discovered services and their check results"""
    defaults = plugin.discovery_default_parameters
    services = list(
        call_with(
            plugin.discovery_function,
            params=[defaults] if plugin.discovery_ruleset_type == "all" else defaults,
            **sections,
        )
    )
    return {
        "discovery": list(map(str, services)),
        "results": {
            service.item or "": check_results(plugin, sections, service.item)
            for service in services
        },
    }


def inventorized(plugin: Plugin, sections: Mapping[str, object]) -> list[str]:
    """Inventory results with default parameters"""
    # 2.4.0 calls them inventory_function / inventory_default_parameters
    function = getattr(plugin, "function", getattr(plugin, "inventory_function", None))
    defaults = getattr(plugin, "defaults", getattr(plugin, "inventory_default_parameters", None))
    return list(map(str, call_with(function, params=defaults, **sections)))


def evaluated(
    plugin: Plugin,
    string_table: object,
    checks: Mapping[str, Sequence[Plugin]],
    inventories: Mapping[str, Sequence[Plugin]],
) -> Mapping[str, object]:
    """Parsed section plus discovery, check and inventory results of every subscriber"""
    name = str(plugin.parsed_section_name)
    parsed = plugin.parse_function(string_table)
    return (
        {"section": None}
        if parsed is None
        else {
            "section": described(parsed),
            "checks": {
                str(check.name): checked(check, section_kwargs(check, name, parsed))
                for check in checks.get(name, ())
            },
            "inventory": {
                str(inv.name): inventorized(inv, section_kwargs(inv, name, parsed))
                for inv in inventories.get(name, ())
            },
        }
    )


@dataclass
class Run:
    """What one run of the tool needs and collects"""

    cli_args: Args
    policy: ErrorPolicy
    status: Status
    tmp_dir: Path
    results: dict[str, object] = field(default_factory=dict)

    def loaded(
        self, paths: Sequence[Path], load: Callable[[Path], object]
    ) -> Mapping[Path, object]:
        """@load applied to every path, failures reported once per file instead of per plugin"""

        def guarded(path: Path) -> object:
            try:
                return load(path)
            except Exception as exc:
                if line := self.policy.handle(exc, path):
                    console.print(line)
                return None

        return {path: data for path in paths if (data := guarded(path)) is not None}

    def apply(
        self,
        kind: str,
        plugins: Mapping[str, Plugin],
        inputs: Mapping[Path, object],
        outcome: Callable[[Plugin, object], Mapping[str, object] | None],
    ) -> None:
        """Applies every plugin to every input; prints and stores what comes out.
        @outcome returns None for an input the plugin does not apply to"""
        console.print(f"Apply {len(plugins)} {kind} plugins to {len(inputs)} files ..")
        for name, plugin in plugins.items():
            started = time.time()
            counts: Counter[str] = Counter()
            lines = []
            for path, data in inputs.items():
                key = f"{name}:{path.name}"
                self.status.update(f"plugin=[cyan]{name}[/]:[yellow]{path.name}[/] ..")
                try:
                    with frozen_time(MOCKED_TIME):
                        result = outcome(plugin, data)
                except Exception as exc:
                    if line := self.policy.handle(exc, path):
                        counts["errors"] += 1
                        lines.append(line)
                        self.results[key] = {"error": repr(exc)}
                    continue
                counts["not applied" if result is None else "applied"] += 1
                if result is not None:
                    self.results[key] = result
                if result is not None or self.cli_args.show_all:
                    lines.append(f"  - {'❌' if result is None else '✅'} {path.name}")
            if counts["applied"] or counts["errors"] or self.cli_args.show_all:
                duration = (
                    ""
                    if self.cli_args.suppress_duration
                    else f", took {int((time.time() - started) * 1000)}ms"
                )
                console.print(f"{kind} plugin [bold]{name!r}[/]", *lines, sep="\n")
                console.print(
                    f"  applied: {counts['applied']}, not applied: {counts['not applied']}"
                    f", errors: {counts['errors']}{duration}"
                )


def warn_generator_parse_functions(plugins: Mapping[str, Plugin]) -> None:
    """Prints the plugins whose parse function is a generator (it must return)"""
    for name, plugin in plugins.items():
        if inspect.isgeneratorfunction(plugin.parse_function):
            console.print(f"[red]parse function of {name!r} is a generator[/]")


def check(run: Run) -> None:
    """Runs SNMP and agent section plugins against the given walks and agent outputs"""
    run.status.update("load plugins ..")
    plugins, errors = loaded_plugins()
    for error in errors:
        console.print(f"ERROR: {error}")
    if errors:
        raise SystemExit(1)

    filters = comma_set(run.cli_args.filter_sections)
    ignored = BROKEN_WALKS | comma_set(run.cli_args.ignore_walks)
    snmp_plugins = selected(plugins.snmp_sections, filters)
    agent_plugins = selected(plugins.agent_sections, filters)
    checks = subscribers(plugins.check_plugins)
    inventories = subscribers(plugins.inventory_plugins)
    console.print(
        f"Found {len(snmp_plugins)} SNMP section, {len(agent_plugins)} agent section,"
        f" {len(plugins.check_plugins)} check and {len(plugins.inventory_plugins)}"
        " inventory plugins"
    )
    warn_generator_parse_functions(snmp_plugins)
    warn_generator_parse_functions(agent_plugins)

    run.status.update("read agent outputs ..")
    run.apply(
        "agent section",
        agent_plugins,
        run.loaded(
            input_files(run.cli_args.agent_outputs, ignored),
            lambda path: agent_sections(path.read_bytes()),
        ),
        lambda plugin, sections: (
            evaluated(plugin, sections[name], checks, inventories)
            if (name := str(plugin.name)) in sections
            else None
        ),
    )

    run.status.update("read SNMP walks ..")
    run.apply(
        "SNMP section",
        snmp_plugins,
        run.loaded(
            input_files(run.cli_args.snmp_walks, ignored),
            lambda path: walk_backend(path, run.tmp_dir),
        ),
        lambda plugin, backend: (
            {
                "string_table": (string_table := snmp_string_table(plugin, backend)),
                **evaluated(plugin, string_table, checks, inventories),
            }
            if snmp_detected(plugin, backend)
            else None
        ),
    )


@contextmanager
def profiled(path: Path) -> Iterator[None]:
    """Profiles the block, dumps the stats to @path"""
    with cProfile.Profile() as profiler:
        yield
    pstats.Stats(profiler).sort_stats("cumtime").dump_stats(path)
    console.print(f"uvx snakeviz {path}")


def log() -> logging.Logger:
    """Convenience function retrieves 'our' logger"""
    return logging.getLogger("trickkiste.cmk-check-plugins")


def main(args: Sequence[str] | None = None) -> int:
    """See module docstring"""
    traceback.install()
    cli_args = parse_arguments(sys.argv[1:] if args is None else args)
    setup_logging(log(), level=cli_args.log_level, file_path=cli_args.log_file)
    policy = ErrorPolicy(
        raise_types=None if cli_args.raise_error is None else comma_set(cli_args.raise_error),
        ignore_types=comma_set(cli_args.ignore_error),
    )
    results: dict[str, object] = {}
    try:
        with ExitStack() as stack:
            run = Run(
                cli_args=cli_args,
                policy=policy,
                status=stack.enter_context(console.status("start ..")),
                tmp_dir=Path(
                    stack.enter_context(tempfile.TemporaryDirectory(prefix="cmk-check-plugins-"))
                ),
                results=results,
            )
            if cli_args.profile:
                stack.enter_context(profiled(cli_args.profile))
            check(run)
    except KeyboardInterrupt:
        console.print("[yellow]interrupted[/]")
    finally:
        RESULTS_FILE.write_text(json.dumps(results, sort_keys=True, indent=4))
        console.print(f"results written to {RESULTS_FILE}")
        if cli_args.error_file:
            cli_args.error_file.write_text("".join(f"{path}\n" for path in sorted(policy.failed)))
    return 1 if policy.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
