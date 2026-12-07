#!/bin/bash
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# --build_manual_tests: target patterns skip manual targets otherwise. Not in
# --config=mypy: the community-only GitHub checks can't load all of them.
bazel build \
    --keep_going \
    --aspects=//bazel/tools:aspects.bzl%mypy_aspect \
    --output_groups=mypy \
    --build_manual_tests \
    ...
