#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""A module with doctests, also in its docstring

>>> double(halve(4))
4
"""

import warnings


def double(x: int) -> int:
    """
    >>> double(2)
    4
    """
    return 2 * x


def halve(x: int) -> int:
    """
    >>> halve(4)
    2
    """
    return x // 2


def old_halve(x: int) -> int:
    """
    >>> old_halve(4)
    2
    """
    warnings.warn("use halve", DeprecationWarning, stacklevel=2)
    return halve(x)
