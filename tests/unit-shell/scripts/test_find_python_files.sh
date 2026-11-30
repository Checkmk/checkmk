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

test_lists_a_py_file_whose_name_is_no_utf8() {
    local dir name
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")
    name="${dir}/$(printf 'b\377d.py')"
    : >"${name}"

    # As most callers set the locale, with LANG alone
    output=$(printf '%s\0' "${name}" | (
        unset LC_ALL LC_CTYPE
        LANG=C.UTF-8 filter_for_python_files false 2>/dev/null
    ))

    assertEquals "${name}" "${output}"
}

# A UTF-8 locale of a language, whose collation tells apart fewer names than C.UTF-8's. CI images
# have none.
language_locale() {
    locale -a 2>/dev/null | grep -i -E '^[a-z]{2}_[A-Z]{2}\.utf-?8$' | head -n 1
}

test_lists_py_files_whose_names_differ_only_in_bytes_that_are_no_utf8() {
    local locale dir first second
    locale=$(language_locale)
    [ -n "${locale}" ] || startSkipping
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")
    first="${dir}/$(printf 'a\376.py')"
    second="${dir}/$(printf 'a\377.py')"
    : >"${first}"
    : >"${second}"

    output=$(printf '%s\0' "${first}" "${second}" |
        LC_ALL=${locale} filter_for_python_files false 2>/dev/null)

    assertEquals "$(printf '%s\n' "${first}" "${second}")" "${output}"
}

list_files_with_a_find_error() {
    local dir="$1"
    : >"${dir}/module.py"
    (
        # As find does on an unreadable directory: it lists the other files, then fails.
        get_candidates_from_filesystem() {
            printf '%s\0' "${dir}/module.py"
            return 1
        }
        main 2>/dev/null
    )
}

test_lists_the_files_also_after_a_find_error() {
    local dir
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")

    output=$(list_files_with_a_find_error "${dir}")

    assertEquals "${dir}/module.py" "${output}"
}

test_fails_after_a_find_error() {
    local dir
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")

    list_files_with_a_find_error "${dir}" >/dev/null

    assertNotEquals "exit code" 0 $?
}

test_fails_after_a_grep_error_while_listing_the_checkout() {
    local dir
    dir=$(mktemp -d "${SHUNIT_TMPDIR}/files.XXXXXX")
    : >"${dir}/module.py"

    (
        # grep fails on the file that vanished after the candidates were collected.
        get_candidates_from_filesystem() {
            printf '%s\0' "${dir}/module.py" "${dir}/vanished"
        }
        main >/dev/null 2>&1
    )

    assertNotEquals "exit code" 0 $?
}

# shellcheck disable=SC1090
. "${UNIT_SH_SHUNIT2}"
