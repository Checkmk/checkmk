#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# The script checks the git repository it lives in, so each test copies it into a new one.

# In a hook or under git rebase -x, git's variables would point the tests at that repository.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)
# Hooks, signing and other settings of the user or the system stay out, too.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null

setUp() {
    REPO=$(mktemp -d "${SHUNIT_TMPDIR}/repo.XXXXXX")
    git -C "${REPO}" init -q
    mkdir "${REPO}/scripts"
    cp "${UNIT_SH_REPO_PATH}/scripts/check_no_py_test.sh" "${REPO}/scripts/"
}

add_file() {
    mkdir -p "$(dirname "${REPO}/$1")"
    printf '%b' "$2" >"${REPO}/$1"
    git -C "${REPO}" add "$1"
}

test_accepts_a_known_offender() {
    add_file a/BUILD 'load("@rules_python//python:defs.bzl", "py_test")\n\npy_test(\n    name = "a",\n)\n'
    add_file b/BUILD 'py_cmk_test(name = "b")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD)

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_reports_a_new_offender() {
    add_file a/BUILD 'py_test(name = "a")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 1 $?
    assertEquals "$(printf '%s\n' 'Found BUILD files using py_test directly, use py_cmk_test instead:' a/BUILD)" "${output}"
}

test_finds_each_kind_of_direct_use() {
    add_file a/BUILD 'load("@rules_python//python:defs.bzl", my_test = "py_test")\n\nmy_test(name = "a")\n'
    add_file b/BUILD '[\n    py_test(name = n)\n    for n in ["b"]\n]\n'
    add_file c/BUILD.bazel 'py_test(name = "c")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 1 $?
    assertEquals "$(printf '%s\n' 'Found BUILD files using py_test directly, use py_cmk_test instead:' a/BUILD b/BUILD c/BUILD.bazel)" "${output}"
}

test_reports_a_known_offender_that_no_longer_uses_py_test() {
    add_file a/BUILD 'py_cmk_test(name = "a")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD)

    assertEquals "exit code" 1 $?
    assertEquals "$(printf '%s\n' 'BUILD files no longer using py_test but still listed as exception:' a/BUILD)" "${output}"
}

test_accepts_a_known_offender_whose_name_git_would_quote() {
    add_file 'ä b/BUILD' 'py_test(name = "a")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender 'ä b/BUILD')

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_ignores_comments() {
    add_file a/BUILD '# load("@aspect_rules_py//py:defs.bzl", "py_test")\n# py_test(name = "a")\n'
    add_file b/BUILD 'py_library(name = "b")  # "py_test"\n'

    output=$("${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_ignores_the_output_settings_of_git() {
    add_file a/BUILD 'py_test(name = "a")\n'
    git -C "${REPO}" config color.grep always
    git -C "${REPO}" config grep.column true

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD)

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_ignores_submodules() {
    local sub
    sub=$(mktemp -d "${SHUNIT_TMPDIR}/sub.XXXXXX")
    git -C "${sub}" init -q
    printf 'py_test(name = "s")\n' >"${sub}/BUILD"
    git -C "${sub}" add BUILD
    git -C "${sub}" -c user.name=test -c user.email=test@example.com commit -q -m sub
    git -C "${REPO}" -c protocol.file.allow=always submodule add -q "${sub}" sub
    git -C "${REPO}" config submodule.recurse true
    assertTrue "the submodule is in place" "[ -f '${REPO}/sub/BUILD' ]"

    output=$("${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_checks_its_own_repository_when_called_through_a_symlink() {
    add_file a/BUILD 'py_test(name = "a")\n'
    local link
    link=$(mktemp -d "${SHUNIT_TMPDIR}/link.XXXXXX")/check_no_py_test.sh
    ln -s "${REPO}/scripts/check_no_py_test.sh" "${link}"

    output=$("${link}")

    assertEquals "exit code" 1 $?
    assertContains "${output}" "a/BUILD"
}

test_fails_outside_a_checkout() {
    add_file a/BUILD 'py_test(name = "a")\n'
    local outside
    outside=$(mktemp -d "${SHUNIT_TMPDIR}/outside.XXXXXX")
    mkdir "${outside}/scripts"
    cp "${REPO}/scripts/check_no_py_test.sh" "${outside}/scripts/"

    # Run from another repository, which it must not check instead
    output=$(cd "${REPO}" && GIT_CEILING_DIRECTORIES="${SHUNIT_TMPDIR}" "${outside}/scripts/check_no_py_test.sh" 2>/dev/null)

    assertEquals "exit code" 1 $?
    assertEquals "" "${output}"
}

test_ignores_the_pathspec_variables_of_git() {
    add_file a/BUILD 'py_test(name = "a")\n'

    output=$(GIT_LITERAL_PATHSPECS=1 "${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 1 $?
    assertContains "${output}" "a/BUILD"
}

test_checks_the_whole_repository_with_git_dir_set() {
    # As in git rebase -x or a hook of a linked worktree
    add_file a/BUILD 'py_test(name = "a")\n'

    output=$(GIT_DIR="${REPO}/.git" "${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 1 $?
    assertContains "${output}" "a/BUILD"
}

test_reports_a_failing_git_grep_instead_of_lists() {
    add_file a/BUILD 'py_test(name = "a")\n'
    printf 'garbage' >"${REPO}/.git/index"

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD 2>/dev/null)

    assertEquals "exit code" 1 $?
    assertEquals "Could not search the BUILD files for py_test, git grep failed." "${output}"
}

test_rejects_an_unknown_argument_after_a_known_offender() {
    add_file a/BUILD 'py_test(name = "a")\n'
    add_file b/BUILD 'py_test(name = "b")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD --known-ofender b/BUILD)

    assertEquals "exit code" 1 $?
    assertEquals "$(printf '%s\n' 'Unknown argument: --known-ofender' 'usage: check_no_py_test.sh [--known-offender <BUILD file>]...')" "${output}"
}

test_rejects_a_known_offender_option_without_a_file() {
    add_file a/BUILD 'py_test(name = "a")\n'

    output=$(timeout 10 "${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD --known-offender)

    assertEquals "exit code" 1 $?
    assertEquals "$(printf '%s\n' 'Missing BUILD file after --known-offender' 'usage: check_no_py_test.sh [--known-offender <BUILD file>]...')" "${output}"
}

test_accepts_a_known_offender_listed_twice() {
    add_file a/BUILD 'py_test(name = "a")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh" --known-offender a/BUILD --known-offender a/BUILD)

    assertEquals "exit code" 0 $?
    assertEquals "" "${output}"
}

test_finds_an_offender_in_a_file_with_a_nul_byte() {
    add_file a/BUILD '# a NUL byte: \0\npy_test(name = "a")\n'

    output=$("${REPO}/scripts/check_no_py_test.sh")

    assertEquals "exit code" 1 $?
    assertContains "${output}" "a/BUILD"
}

# shellcheck disable=SC1090
. "${UNIT_SH_SHUNIT2}"
