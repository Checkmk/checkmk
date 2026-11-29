#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

oneTimeSetUp() {
    # shellcheck disable=SC1091
    MK_SOURCE_ONLY=true . "${UNIT_SH_REPO_PATH}/scripts/find-python-files"
    return 0 # The script's last line, which would run main, fails when sourced like this.
}

filter_files_with_a_grep_error() {
    local dir="$1"
    : >"${dir}/module.py"
    printf '#!/usr/bin/env python3\n' >"${dir}/tool"
    # grep fails on the file that vanished after the candidates were collected.
    printf '%s\0' "${dir}/module.py" "${dir}/vanished" "${dir}/tool" |
        filter_for_python_files false 2>/dev/null
}

test_lists_the_py_files_also_after_a_grep_error() {
    local dir
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")

    output=$(filter_files_with_a_grep_error "${dir}")

    assertEquals "$(printf '%s\n' "${dir}/module.py" "${dir}/tool")" "${output}"
}

test_fails_after_a_grep_error() {
    local dir
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")

    filter_files_with_a_grep_error "${dir}" >/dev/null

    assertNotEquals "exit code" 0 $?
}

# shellcheck disable=SC1090
. "${UNIT_SH_SHUNIT2}"
