#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import ast
from collections.abc import Iterator
from typing import override

from cmk.astrein.framework import ASTVisitorChecker


class UnusedPrivateNameChecker(ASTVisitorChecker):
    """Detects private module-level names that their module never reads.

    Decorated definitions are skipped, as decorators may register them elsewhere.
    So are unpacking targets, where an underscore marks a discarded value.
    """

    checker_id = "unused-private-name"
    summary = "Requires private module-level names to be read in their module"

    @override
    def visit_Module(self, node: ast.Module) -> None:
        read_names = _read_names(node)
        first_bindings: dict[str, ast.stmt] = {}
        for name, binding in _module_bindings(node):
            first_bindings.setdefault(name, binding)

        for name, binding in first_bindings.items():
            if _is_private(name) and name not in read_names:
                self.add_error(
                    f"{name} is never read in its module: remove it,"
                    " or drop the leading underscore if other modules use it",
                    binding,
                )


def _is_private(name: str) -> bool:
    is_dunder = name.startswith("__") and name.endswith("__")
    return name.startswith("_") and name != "_" and not is_dunder


def _module_bindings(node: ast.AST) -> Iterator[tuple[str, ast.stmt]]:
    for child in ast.iter_child_nodes(node):
        match child:
            case ast.Assign(targets=targets):
                for target in targets:
                    if isinstance(target, ast.Name):
                        yield target.id, child
            case ast.AnnAssign(target=ast.Name(id=name)) | ast.TypeAlias(name=ast.Name(id=name)):
                yield name, child
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                if not child.decorator_list:
                    yield child.name, child
            case _:
                yield from _module_bindings(child)


def _read_names(module: ast.Module) -> set[str]:
    return {
        node.id
        for node in ast.walk(module)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
