#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Base framework for AST-based code quality checkers."""

import ast
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import ClassVar

from cmk.astrein.suppressions import Suppression


@dataclass(frozen=True)
class CheckerError:
    """Represents a checker violation."""

    message: str
    line: int
    column: int
    file_path: Path
    checker_id: str


def is_test_directory(parts: Sequence[str], index: int) -> bool:
    """Whether parts[index] of a path holds tests: a tests/, a <package>_tests/ right in the
    directory of a package below a packages/ directory, or non-free/nonfree_tests/."""
    name = parts[index]
    return (
        name == "tests"
        or (name.endswith("_tests") and index >= 2 and parts[index - 2] == "packages")
        or (name == "nonfree_tests" and index == 1 and parts[0] == "non-free")
    )


class ASTVisitorChecker(ast.NodeVisitor):
    checker_id: ClassVar[str]
    """Unique kebab-case id naming what is checked, for selection, suppressions and reports."""
    summary: ClassVar[str]
    """One-line description of what the checker enforces."""
    excluded_globs: ClassVar[frozenset[str]] = frozenset()
    """Repo-relative glob patterns (``PurePosixPath.full_match``) of files the checker skips."""

    def __init__(self, file_path: Path, repo_root: Path):
        self.file_path = file_path
        self.repo_root = repo_root
        self.errors: list[CheckerError] = []
        self.suppressions: Sequence[Suppression] = []
        self.used_suppressions: set[Suppression] = set()

    def _find_suppression(self, node: ast.AST) -> Suppression | None:
        line = getattr(node, "lineno", None)
        if line is None:
            return None
        return next((s for s in self.suppressions if s.covers(line)), None)

    def add_error(self, message: str, node: ast.AST) -> None:
        if (suppression := self._find_suppression(node)) is not None:
            self.used_suppressions.add(suppression)
            return

        self.errors.append(
            CheckerError(
                message=message,
                line=node.lineno if hasattr(node, "lineno") else 0,
                column=node.col_offset if hasattr(node, "col_offset") else 0,
                file_path=self.file_path.relative_to(self.repo_root),
                checker_id=self.checker_id,
            )
        )

    def check(self, tree: ast.AST, suppressions: Sequence[Suppression]) -> list[CheckerError]:
        if not self.applies_to(PurePosixPath(self.file_path.relative_to(self.repo_root))):
            return []
        self.suppressions = [s for s in suppressions if s.checker_id == self.checker_id]
        self.used_suppressions = set()
        self.errors = []
        self.visit(tree)
        return self.errors

    def applies_to(self, relative_path: PurePosixPath) -> bool:
        """Override to skip files by more than ``excluded_globs``."""
        return not any(relative_path.full_match(glob) for glob in self.excluded_globs)


#: A callable that creates a checker for a given file.
#: Checker classes satisfy this directly; use ``functools.partial`` to bind
#: extra arguments (e.g. a pre-loaded config) before passing to ``run_checkers``.
CheckerFactory = Callable[[Path, Path], ASTVisitorChecker]
