#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Top-level marker for the ``tests`` package.

Kept as a regular package so this directory wins against the unrelated
``tests/`` directories elsewhere in the repository (e.g.
``bazel/tools/shared_typing/tests/``): they are namespace portions,
and Python imports a regular package before any namespace portion.
"""
