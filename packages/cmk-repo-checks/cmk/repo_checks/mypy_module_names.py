#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Check that one mypy run over all code could tell each module by its name.

mypy names a source file after its path below the nearest import root: an entry of MYPYPATH or
of the mypy_path of mypy.ini, or the current directory (explicit_package_bases). A per-target run
sees the import roots of its target and its deps, one run over all code sees all of them, and two
files with the same name collide there: the tests/ directories of the packages all give names
below a top-level tests, and a test folder that is an import root gives bare names.

This check names the sources of the Python targets that mypy checks (all but those tagged
no-mypy), with the import roots of all Python targets, as that one run would. It uses mypy's own
code, in a tree of empty files that holds only these sources, as a Bazel action sees only its
inputs. It fails on module names of several files, or of a module and a package, that are not
known offenders, and on known offenders that are gone, so the list can only shrink. Files whose
names only the analysis of their rule knows, like the outputs of _python_types, stay unseen.

Run it from the repository root:
    bazel run //packages/cmk-repo-checks:mypy_module_names
"""

import argparse
import contextlib
import functools
import json
import os
import posixpath
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from mypy.find_sources import InvalidSourceList, SourceFinder
from mypy.fscache import FileSystemCache
from mypy.main import process_options

from cmk.repo_checks.bazel_lint_coverage import label_to_path, parse_known_offenders

KNOWN_OFFENDERS_FILE: Final = Path("packages/cmk-repo-checks/mypy_module_names_known_offenders.txt")
MYPY_INI: Final = Path("mypy.ini")
PYTHON_RULE_CLASSES: Final = ("py_library", "py_binary", "py_test")
PYTHON_RULES: Final = f'kind("^({"|".join(PYTHON_RULE_CLASSES)}) rule$", //...)'
PY_EXTENSIONS: Final = (".py", ".pyi")
HINT: Final = (
    "Give each file a module name of its own. A package's tests go into <package>_tests/ in its"
    " directory, with _ for -, e.g. packages/cmk-ec/cmk_ec_tests/ (see"
    " doc/documentation/dev-testing-classification.rst). A test folder that is an import root"
    " gives its modules bare names: drop the imports of its target, and import them by their full"
    " name."
)

type ModuleName = str
# Relative to the repository; a package directory ends with a slash.
type RepoPath = str


class QueryError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    rule_class: str
    srcs: Sequence[str]
    imports: Sequence[str]
    tags: Sequence[str]
    outputs: Sequence[str]
    # The deps, or for an alias its actual rule.
    deps: Sequence[str]


@dataclass(frozen=True)
class Name:
    module: ModuleName
    # The import root the module name starts at.
    root: RepoPath


def parse_rules(lines: Iterable[str]) -> dict[str, Rule]:
    """The rules of `bazel query --output=streamed_jsonproto`, by label."""
    rules = {}
    for line in lines:
        target = json.loads(line)
        if target["type"] != "RULE":
            continue
        rule = target["rule"]
        attributes: dict[str, list[str]] = defaultdict(list)
        for attribute in rule.get("attribute", []):
            # With --noproto:flatten_selects, a select() keeps its branches: take all their values.
            branches = [
                entry
                for element in attribute.get("selectorList", {}).get("elements", [])
                for entry in element["entries"]
            ]
            for value in branches or [attribute]:
                if "stringValue" in value:
                    attributes[attribute["name"]].append(str(value["stringValue"]))
                attributes[attribute["name"]].extend(map(str, value.get("stringListValue", [])))
        rules[str(rule["name"])] = Rule(
            rule_class=str(rule["ruleClass"]),
            srcs=attributes["srcs"],
            imports=attributes["imports"],
            tags=attributes["tags"],
            outputs=[str(s) for s in rule.get("ruleOutput", [])],
            deps=[*attributes["deps"], *attributes["actual"]],
        )
    return rules


def target_sources(rules: Mapping[str, Rule]) -> dict[str, frozenset[RepoPath]]:
    """The .py and .pyi files of each Python rule that mypy checks, as repository paths.

    Like the files of the mypy aspect: those of the rules in srcs, too, and the outputs of other
    rules, or a rule's own label if no output is known and it names a Python file. An alias stands
    for its actual rule. A rule without such files gets no mypy run.
    """

    @functools.cache
    def files(label: str) -> frozenset[RepoPath]:
        rule = rules.get(label)
        if rule is not None and rule.rule_class == "alias":
            return frozenset[RepoPath]().union(*(files(actual) for actual in rule.deps))
        if rule is not None and rule.rule_class in ("filegroup", *PYTHON_RULE_CLASSES):
            return frozenset[RepoPath]().union(*(files(src) for src in rule.srcs))
        file_labels = rule.outputs if rule is not None and rule.outputs else [label]
        return frozenset(
            path
            for path in map(label_to_path, file_labels)
            if path and path.endswith(PY_EXTENSIONS) and "/_virtual_imports/" not in path
        )

    return {
        label: paths
        for label, rule in rules.items()
        if rule.rule_class in PYTHON_RULE_CLASSES
        and "no-mypy" not in rule.tags
        and (paths := files(label))
    }


def source_groups(rules: Mapping[str, Rule]) -> set[str]:
    """The filegroups and aliases that the srcs of the Python rules reach, also through others."""
    found = set()
    pending = [
        src
        for rule in rules.values()
        if rule.rule_class in PYTHON_RULE_CLASSES
        for src in rule.srcs
    ]
    while pending:
        label = pending.pop()
        rule = rules.get(label)
        if rule is not None and rule.rule_class in ("filegroup", "alias") and label not in found:
            found.add(label)
            pending.extend(rule.deps if rule.rule_class == "alias" else rule.srcs)
    return found


def import_roots(rules: Mapping[str, Rule]) -> dict[RepoPath, list[str]]:
    """The directories that the imports of the Python rules add, relative to the repository,
    with these rules."""
    roots: dict[RepoPath, set[str]] = defaultdict(set)
    for label, rule in rules.items():
        if rule.rule_class not in PYTHON_RULE_CLASSES or not label.startswith("//"):
            continue
        package = label[2:].partition(":")[0]
        for imp in rule.imports:
            root = posixpath.normpath(posixpath.join(package, imp))
            if root != ".." and not root.startswith("../"):
                roots[root].add(label)
    return {root: sorted(labels) for root, labels in sorted(roots.items())}


@contextlib.contextmanager
def _unset_environment_variable(name: str) -> Iterator[None]:
    """Unset the variable, and give it back its old value, or none, afterwards."""
    value = os.environ.pop(name, None)
    try:
        yield
    finally:
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def module_names(
    paths: Collection[RepoPath], roots: Iterable[RepoPath], mypy_ini: Path
) -> tuple[dict[RepoPath, Name], dict[RepoPath, str]]:
    """The module name of each file, as mypy derives it with mypy_ini and the import roots.

    The second result holds the files that mypy refuses to name, with the reason. MYPYPATH of the
    environment doesn't count, and MYPY_CONFIG_FILE_DIR, which mypy sets, stays as it was.
    """
    mypy_ini = mypy_ini.absolute()
    names = {}
    refused = {}
    with (
        tempfile.TemporaryDirectory() as tree,
        contextlib.chdir(tree),
        _unset_environment_variable("MYPYPATH"),
        _unset_environment_variable("MYPY_CONFIG_FILE_DIR"),
    ):
        for path in paths:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).touch()
        shutil.copyfile(mypy_ini, MYPY_INI)
        # The flags of the mypy aspect's runner.
        _, options = process_options(
            ["--config-file", str(MYPY_INI), "--explicit-package-bases"], require_targets=False
        )
        options.mypy_path = [*roots, *options.mypy_path]
        finder = SourceFinder(FileSystemCache(), options)
        for path in sorted(paths):
            try:
                module, base_dir = finder.crawl_up(path)
            except InvalidSourceList as e:
                refused[path] = str(e)
            else:
                # mypy names an __init__ file right in an import root __main__.
                names[path] = Name(module=module or "__main__", root=os.path.relpath(base_dir))
    return names, refused


def collisions(names: Mapping[RepoPath, Name]) -> dict[ModuleName, dict[RepoPath, RepoPath]]:
    """The module names of several files, or of a module and a package, with their import roots.

    The files of a module name map to their import roots, and so do the directories of a
    package of the same name as a module, with a trailing slash, unless the files hold an
    __init__ file of the package. A file whose stem has a dot is a package of its name itself.
    """
    files: dict[ModuleName, dict[RepoPath, RepoPath]] = defaultdict(dict)
    for path, name in names.items():
        files[name.module][path] = name.root
    result = {module: dict(roots) for module, roots in files.items() if len(roots) > 1}

    plain_modules = {n.module for p, n in names.items() if PurePosixPath(p).stem != "__init__"}
    for path, name in names.items():
        parts = name.module.split(".")
        file = PurePosixPath(path)
        # The leading parts of the name that are directories: for an __init__ file all of them.
        directories = len(parts) - (0 if file.stem == "__init__" else len(file.stem.split(".")))
        for depth in range(1, len(parts)):
            package = ".".join(parts[:depth])
            if package not in plain_modules:
                continue
            if depth > directories:
                claim = path
            else:
                directory = file.parents[directories - depth]
                if any(f"{directory}/__init__{ext}" in files[package] for ext in PY_EXTENSIONS):
                    continue
                claim = f"{directory}/"
            result.setdefault(package, dict(files[package]))[claim] = name.root
    return result


@dataclass(frozen=True)
class Result:
    new_collisions: Mapping[ModuleName, Sequence[RepoPath]]
    stale_known_offenders: Sequence[str]
    offenders: Sequence[str]


def evaluate(
    collided: Mapping[ModuleName, Mapping[RepoPath, RepoPath]], known_offenders: set[str]
) -> Result:
    """Compare the collisions with the known offenders, lines of a module name and a path."""
    offenders = [
        f"{module} {path}" for module, roots in sorted(collided.items()) for path in sorted(roots)
    ]
    new = {
        module: new_paths
        for module, roots in sorted(collided.items())
        if (new_paths := [p for p in sorted(roots) if f"{module} {p}" not in known_offenders])
    }
    return Result(
        new_collisions=new,
        stale_known_offenders=sorted(known_offenders - set(offenders)),
        offenders=offenders,
    )


def _listed(items: Sequence[str]) -> str:
    more = f" and {len(items) - 3} more" if len(items) > 3 else ""
    return f"{', '.join(items[:3])}{more}"


def _import_root(root: RepoPath, roots: Mapping[RepoPath, Sequence[str]]) -> str:
    """The import root with the rules that add it, if any."""
    labels = roots.get(root, [])
    return f"import root {root}, from {_listed(labels)}" if labels else f"import root {root}"


def format_report(
    result: Result,
    collided: Mapping[ModuleName, Mapping[RepoPath, RepoPath]],
    refused: Mapping[RepoPath, str],
    roots: Mapping[RepoPath, Sequence[str]],
) -> str:
    lines = []
    if refused:
        lines.append(f"mypy can't name {len(refused)} file(s):")
        lines.extend(f" -- {path}: {reason}" for path, reason in sorted(refused.items()))
    if result.new_collisions:
        lines.append(
            f"Found {len(result.new_collisions)} module name(s) shared by several files or"
            " packages in one mypy run over all code:"
        )
        for module, paths in result.new_collisions.items():
            files = collided[module]
            lines.append(f" -- {module}")
            lines.extend(f"      {path} ({_import_root(files[path], roots)})" for path in paths)
            if others := sorted(set(files) - set(paths)):
                lines.append(f"      also {_listed(others)}")
        lines.append(HINT)
    if result.stale_known_offenders:
        lines.append(
            f"Found {len(result.stale_known_offenders)} known offender(s) that are gone now."
            f" Remove them from {KNOWN_OFFENDERS_FILE}:"
        )
        lines.extend(f" -- {line}" for line in result.stale_known_offenders)
    if not lines:
        lines.append(
            f"mypy module names: no new offenders ({len(result.offenders)} known offenders left)."
        )
    return "\n".join(lines)


def check(
    rules: Mapping[str, Rule], repo_root: Path, *, print_offenders: bool = False
) -> tuple[int, str]:
    """The exit code and the output of the check of the rules, with the files of repo_root."""
    sources = target_sources(rules)
    paths = set[RepoPath]().union(*sources.values())
    roots = import_roots(rules)
    names, refused = module_names(paths, roots, repo_root / MYPY_INI)
    collided = collisions(names)
    known_offenders = parse_known_offenders(
        (repo_root / KNOWN_OFFENDERS_FILE).read_text(encoding="utf-8")
    )
    result = evaluate(collided, known_offenders)
    if print_offenders:
        unnamed = [
            f"# mypy can't name {path}: {reason}" for path, reason in sorted(refused.items())
        ]
        return (1 if refused else 0), "".join(f"{line}\n" for line in [*result.offenders, *unnamed])
    failed = refused or result.new_collisions or result.stale_known_offenders
    return (1 if failed else 0), format_report(result, collided, refused, roots) + "\n"


def _query(repo_root: Path, expression: str) -> dict[str, Rule]:
    process = subprocess.run(
        ["bazel", "query", expression, "--output=streamed_jsonproto", "--noproto:flatten_selects"],
        check=False,
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if process.returncode != 0:
        raise QueryError(
            f"bazel query failed with exit code {process.returncode}:\n"
            f"{expression}\n{process.stderr}"
        )
    return parse_rules(process.stdout.splitlines())


def _query_rules(repo_root: Path) -> dict[str, Rule]:
    expression = f"let t = {PYTHON_RULES} in $t + labels(srcs, $t)"
    rules = _query(repo_root, expression)
    if not rules:
        raise QueryError(f"bazel query returned no rules:\n{expression}")
    # The srcs of the filegroups and the actual rules of the aliases in srcs, down to the files.
    queried: set[str] = set()
    while groups := source_groups(rules) - queried:
        labels = " ".join(f'"{label}"' for label in sorted(groups))
        rules |= _query(repo_root, f"labels(srcs, set({labels})) + labels(actual, set({labels}))")
        queried |= groups
    return rules


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check that one mypy run over all code could tell each module by its name."
    )
    parser.add_argument(
        "--print-offenders",
        action="store_true",
        help="print all current offenders in the known-offenders file format and exit, with the"
        " files that mypy can't name as comments and exit code 1",
    )
    args = parser.parse_args(argv)

    repo_root = Path(os.environ.get("BUILD_WORKSPACE_DIRECTORY", "."))
    try:
        rules = _query_rules(repo_root)
    except QueryError as e:
        sys.stdout.write(f"mypy module names: {e}\n")
        return 2
    exit_code, output = check(rules, repo_root, print_offenders=args.print_offenders)
    sys.stdout.write(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
