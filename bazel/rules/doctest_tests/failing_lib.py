#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# The doctests below fail, raise or skip in the ways that test_doctest_runner.py checks.


def wrong() -> None:
    """
    >>> 2 * 2
    5
    """


def raising() -> None:
    """
    >>> raise ValueError("no value")
    """


def raising_then_wrong() -> None:
    """
    >>> raise ValueError("no value")
    >>> 2 * 2
    5
    """


def wrong_then_raising() -> None:
    """
    >>> 2 * 2
    5
    >>> raise ValueError("no value")
    """


def raising_twice() -> None:
    """
    >>> raise ValueError("first")
    >>> raise KeyError("second")
    """


def invalid() -> None:
    """
    >>> 2 *
    """


def partly_skipped() -> None:
    """
    >>> 2 * 2
    4
    >>> 1 // 0  # doctest: +SKIP
    """


def skipped() -> None:
    """
    >>> 1 // 0  # doctest: +SKIP
    """


def colored() -> None:
    r"""
    >>> print("\x1b[31mred\x1b[0m")
    red
    """


def raising_an_escape() -> None:
    r"""
    >>> raise ValueError("an \x1b escape")
    """


def raising_from_a_module() -> None:
    """
    >>> import json
    >>> json.loads("")
    """


def raising_an_unprintable() -> None:
    """
    >>> class Unprintable(Exception):
    ...     def __str__(self) -> str:
    ...         raise RuntimeError("no str")
    >>> raise Unprintable()
    """


def raising_a_blank_line() -> None:
    r"""
    >>> raise ValueError("\non the second line")
    """
