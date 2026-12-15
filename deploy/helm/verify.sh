#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
mapfile -t files < <(git ls-files --cached --others --exclude-standard deploy/helm)
bazel run //:format.check -- "${files[@]}" MODULE.bazel .prettierignore \
    .github/workflows/pr.yaml Makefile tests/run_tests.sh \
    buildscripts/scripts/build-cmk-helm.groovy
bazel lint //deploy/helm/...
bazel build --config=mypy //deploy/helm:all
bazel test //deploy/helm:unit --test_output=errors
bazel build //deploy/helm:package
