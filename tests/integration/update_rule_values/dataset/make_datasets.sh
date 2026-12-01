#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
#
# Make the rule value datasets of this checkout's release, one per edition,
# into the directory given: every edition, or the editions named after it.
# See README.md. One Bazel invocation per edition: the --cmk_edition flag
# selects the edition's plug-ins, so the editions cannot share a process.
#
#     tests/integration/update_rule_values/dataset/make_datasets.sh /tmp/rule-values [EDITION...]

set -e

if [ $# -lt 1 ]; then
    echo "usage: $0 OUTPUT_DIR [EDITION...]" >&2
    exit 2
fi
output=$(realpath -m "$1") # the tool resolves a relative path against the checkout
shift
editions=("$@")
if [ ${#editions[@]} -eq 0 ]; then
    editions=(community pro ultimate ultimatemt cloud)
fi

cd "$(dirname "$0")/../../../.."
for edition in "${editions[@]}"; do
    bazel run --cmk_edition="$edition" //tests/integration/update_rule_values/dataset:generate -- \
        --output "$output"
done
