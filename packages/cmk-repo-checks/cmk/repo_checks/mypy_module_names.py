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
inputs. It fails on module names of several files, or of a module and a package. Files whose
names only the analysis of their rule knows, like the outputs of _python_types, stay unseen.

It also names the sources of each target with the import roots of the target and all its
transitive deps, as its own run does, and fails on files that one run names differently: there,
an import by the other name would find the file twice, and relative imports and the sections of
mypy.ini would see the other name.

It also fails on files outside the top-level tests/ that one run names below tests, before their
names collide with those of the top-level tests or of other such files. The folders listed in
BELOW_TESTS_EXCEPTIONS_FILE hold such files until they are cleaned up, and it fails on a listed
folder that holds none anymore.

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

MYPY_INI: Final = Path("mypy.ini")
BELOW_TESTS_EXCEPTIONS_FILE: Final = Path(
    "packages/cmk-repo-checks/mypy_module_names_tests_exceptions.txt"
)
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
BELOW_TESTS_HINT: Final = (
    "Only the files of the top-level tests/ get module names below tests. Other tests/ folders get"
    " them right below an import root, or with an __init__.py below a directory that is no valid"
    " package name: give their files names of their own. A package's tests go into"
    " <package>_tests/ in its directory, with _ for -, e.g. packages/cmk-ec/cmk_ec_tests/ (see"
    " doc/documentation/dev-testing-classification.rst)."
)
RENAMED_HINT: Final = (
    "Give each file the same module name in all runs. A name that is shorter in one run comes from"
    " another target that makes a directory of the file an import root: drop these imports. A"
    " longer one comes from an import root that the file's own targets lack: add it to their"
    " imports."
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


def target_import_roots(rules: Mapping[str, Rule]) -> dict[str, frozenset[RepoPath]]:
    """The import roots of each Python rule in its own mypy run.

    Those of the rule itself and of its transitive deps.
    """

    @functools.cache
    def roots(label: str) -> frozenset[RepoPath]:
        rule = rules.get(label)
        if rule is None or rule.rule_class not in ("alias", *PYTHON_RULE_CLASSES):
            return frozenset()
        return frozenset(import_roots({label: rule})).union(*map(roots, rule.deps))

    return {
        label: roots(label)
        for label, rule in rules.items()
        if rule.rule_class in PYTHON_RULE_CLASSES
    }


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


def target_module_names(
    sources: Mapping[str, Collection[RepoPath]],
    roots: Mapping[str, frozenset[RepoPath]],
    mypy_ini: Path,
) -> dict[str, dict[RepoPath, Name]]:
    """The module names of the sources of each target in its own run, with its import roots.

    Targets with the same import roots share one tree of their sources. A Bazel action has the
    files of the deps instead of those of the other targets. Their __init__ files only matter
    where mypy stops at a directory that isn't a valid package name.
    """
    paths_by_roots: dict[frozenset[RepoPath], set[RepoPath]] = defaultdict(set)
    for label, paths in sources.items():
        paths_by_roots[roots[label]].update(paths)
    names_by_roots = {r: module_names(p, r, mypy_ini)[0] for r, p in paths_by_roots.items()}
    return {
        label: {
            p: names_by_roots[roots[label]][p] for p in paths if p in names_by_roots[roots[label]]
        }
        for label, paths in sources.items()
    }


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
class NamedBelowTests:
    # The files outside the top-level tests/ that one run names below tests, but for those in the
    # folders of the exceptions, with their names.
    offenders: Mapping[RepoPath, ModuleName]
    # The exceptions whose folders hold no such file, as listed.
    stale_exceptions: Sequence[RepoPath]


def named_below_tests(
    names: Mapping[RepoPath, Name], exceptions: Collection[RepoPath]
) -> NamedBelowTests:
    """The files outside the top-level tests/ that one run names below tests, and the exceptions
    whose folders hold none of them."""
    named = sorted(
        (path, name.module)
        for path, name in names.items()
        if name.module.partition(".")[0] == "tests" and not path.startswith("tests/")
    )
    # The entries as listed, with their folders.
    folders = {entry: f"{entry.rstrip('/')}/" for entry in exceptions}
    return NamedBelowTests(
        offenders={
            path: module for path, module in named if not path.startswith(tuple(folders.values()))
        },
        stale_exceptions=sorted(
            entry
            for entry, folder in folders.items()
            if not any(path.startswith(folder) for path, _ in named)
        ),
    )


@dataclass(frozen=True)
class Renaming:
    # The name in one run over all code.
    name: Name
    # The other names in the runs of the file's own targets, with these targets.
    other_names: Mapping[ModuleName, Sequence[str]]


def renamings(
    names: Mapping[RepoPath, Name], target_names: Mapping[str, Mapping[RepoPath, Name]]
) -> dict[RepoPath, Renaming]:
    """The files that one run over all code names differently than the runs of their targets."""
    other_names: dict[RepoPath, dict[ModuleName, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for label, own_names in sorted(target_names.items()):
        for path, name in own_names.items():
            if path in names and name.module != names[path].module:
                other_names[path][name.module].append(label)
    return {
        path: Renaming(name=names[path], other_names=dict(others))
        for path, others in sorted(other_names.items())
    }


def _listed(items: Sequence[str]) -> str:
    more = f" and {len(items) - 3} more" if len(items) > 3 else ""
    return f"{', '.join(items[:3])}{more}"


def _import_root(root: RepoPath, roots: Mapping[RepoPath, Sequence[str]]) -> str:
    """The import root with the rules that add it, if any."""
    labels = roots.get(root, [])
    return f"import root {root}, from {_listed(labels)}" if labels else f"import root {root}"


def format_report(
    collided: Mapping[ModuleName, Mapping[RepoPath, RepoPath]],
    renamed: Mapping[RepoPath, Renaming],
    refused: Mapping[RepoPath, str],
    roots: Mapping[RepoPath, Sequence[str]],
    below_tests: NamedBelowTests,
) -> str:
    lines = []
    if refused:
        lines.append(f"mypy can't name {len(refused)} file(s):")
        lines.extend(f" -- {path}: {reason}" for path, reason in sorted(refused.items()))
    if collided:
        lines.append(
            f"Found {len(collided)} module name(s) shared by several files or packages in one"
            " mypy run over all code:"
        )
        for module, files in sorted(collided.items()):
            lines.append(f" -- {module}")
            lines.extend(
                f"      {path} ({_import_root(root, roots)})"
                for path, root in sorted(files.items())
            )
        lines.append(HINT)
    if renamed:
        lines.append(
            f"Found {len(renamed)} file(s) that one mypy run over all code names differently"
            " than the runs of their own targets:"
        )
        for path, renaming in sorted(renamed.items()):
            lines.append(f" -- {path}")
            lines.append(
                f"      {renaming.name.module} in one run"
                f" ({_import_root(renaming.name.root, roots)})"
            )
            lines.extend(
                f"      {module} in {', '.join(labels)}"
                for module, labels in renaming.other_names.items()
            )
        lines.append(RENAMED_HINT)
    if below_tests.offenders:
        lines.append(
            f"Found {len(below_tests.offenders)} file(s) outside the top-level tests/ that one mypy"
            " run over all code names below tests:"
        )
        lines.extend(f" -- {path} ({module})" for path, module in below_tests.offenders.items())
        lines.append(BELOW_TESTS_HINT)
    if below_tests.stale_exceptions:
        lines.append(
            f"Found {len(below_tests.stale_exceptions)} exception(s) without files that one run"
            f" names below tests. Remove them from {BELOW_TESTS_EXCEPTIONS_FILE}:"
        )
        lines.extend(f" -- {path}" for path in below_tests.stale_exceptions)
    if not lines:
        lines.append("mypy module names: no offenders.")
    return "\n".join(lines)


def check(rules: Mapping[str, Rule], repo_root: Path) -> tuple[int, str]:
    """The exit code and the output of the check of the rules, with the files of repo_root."""
    sources = target_sources(rules)
    paths = set[RepoPath]().union(*sources.values())
    roots = import_roots(rules)
    names, refused = module_names(paths, roots, repo_root / MYPY_INI)
    collided = collisions(names)
    target_names = target_module_names(sources, target_import_roots(rules), repo_root / MYPY_INI)
    renamed = renamings(names, target_names)
    exceptions = parse_known_offenders(
        (repo_root / BELOW_TESTS_EXCEPTIONS_FILE).read_text(encoding="utf-8")
    )
    below_tests = named_below_tests(names, exceptions)
    failed = refused or collided or renamed or below_tests.offenders or below_tests.stale_exceptions
    report = format_report(collided, renamed, refused, roots, below_tests)
    return (1 if failed else 0), report + "\n"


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
    expression = (
        f"let t = {PYTHON_RULES} in $t + labels(srcs, $t)"
        # The aliases among the deps, without loading external packages: all of the repository.
        ' + kind("^alias rule$", //...)'
    )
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
    parser.parse_args(argv)

    repo_root = Path(os.environ.get("BUILD_WORKSPACE_DIRECTORY", "."))
    try:
        rules = _query_rules(repo_root)
    except QueryError as e:
        sys.stdout.write(f"mypy module names: {e}\n")
        return 2
    exit_code, output = check(rules, repo_root)
    sys.stdout.write(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
