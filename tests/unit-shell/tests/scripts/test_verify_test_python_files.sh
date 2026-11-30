#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# In a hook or under git rebase -x, git's variables would point the tests at that repository.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars)
# Settings of the user or the system stay out, too.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null

oneTimeSetUp() {
    # shellcheck disable=SC1091
    MK_SOURCE_ONLY=true . "${UNIT_SH_REPO_PATH}/tests/scripts/verify_test_python_files.sh"
}

test_makes_paths_relative_only_at_their_start() {
    output=$(printf '%s\n' /cmk/packages/cmk-ccc/cmk/ccc/x.py /cmk/scripts/find-python-files |
        relative_paths /cmk)

    assertEquals "$(printf '%s\n' packages/cmk-ccc/cmk/ccc/x.py scripts/find-python-files)" "${output}"
}

repo_with_the_script() {
    local repo
    repo=$(mktemp -d "${SHUNIT_TMPDIR}/repo.XXXXXX")
    git -C "${repo}" init -q
    mkdir -p "${repo}/tests/scripts"
    cp "${UNIT_SH_REPO_PATH}/tests/scripts/verify_test_python_files.sh" "${repo}/tests/scripts/"
    echo "${repo}"
}

test_compares_the_findings_by_their_paths_in_the_checkout() {
    # Both checks find a tool in a directory whose path repeats the one of the checkout.
    local repo tool bin
    repo=$(cd "$(repo_with_the_script)" && pwd -P)
    tool="x${repo}/tool"
    mkdir -p "$(dirname "${repo}/${tool}")" "${repo}/scripts" "${repo}/packages/cmk-repo-checks/cmk/repo_checks"
    printf '#!/usr/bin/env python3\n' >"${repo}/${tool}"
    git -C "${repo}" add "${tool}"
    printf '#!/bin/sh\necho "%s"\n' "${repo}/${tool}" >"${repo}/scripts/find-python-files"
    chmod +x "${repo}/scripts/find-python-files"
    printf 'PYTHON_SUFFIXES = [".py"]\nIGNORE_SUFFIXES = []\nKNOWN_VIOLATIONS = []\n' \
        >"${repo}/packages/cmk-repo-checks/cmk/repo_checks/python_extension_checker.py"
    bin=$(mktemp -d "${SHUNIT_TMPDIR}/bin.XXXXXX")
    cat >"${bin}/bazel" <<EOF
#!/bin/sh
for arg; do
    case "\${arg}" in --test_env=RESULTS_FILE=*) echo " -- ${tool}" >"\${arg#*=RESULTS_FILE=}" ;; esac
done
EOF
    chmod +x "${bin}/bazel"

    # GIT_DIR as in git rebase -x or a hook of a linked worktree
    output=$(GIT_DIR="${repo}/.git" PATH="${bin}:${PATH}" "${repo}/tests/scripts/verify_test_python_files.sh")

    assertEquals "exit code" 0 $?
    assertContains "${output}" "Command 2 (scripts/find-python-files ...): 1 files"
}

test_finds_its_checkout_with_git_dir_set() {
    # As in git rebase -x or a hook of a linked worktree
    local repo
    repo=$(repo_with_the_script)

    output=$(GIT_DIR="${repo}/.git" MK_SOURCE_ONLY=true bash -c \
        '. "$1/tests/scripts/verify_test_python_files.sh" && checkout_top' _ "${repo}")

    assertEquals "$(cd "${repo}" && pwd -P)" "${output}"
}

test_finds_its_checkout_when_reached_through_a_symlink() {
    local repo link
    repo=$(repo_with_the_script)
    link=$(mktemp -d "${SHUNIT_TMPDIR}/link.XXXXXX")/verify_test_python_files.sh
    ln -s "${repo}/tests/scripts/verify_test_python_files.sh" "${link}"

    output=$(MK_SOURCE_ONLY=true bash -c '. "$1" && checkout_top' _ "${link}")

    assertEquals "$(cd "${repo}" && pwd -P)" "${output}"
}

# shellcheck disable=SC1090
. "${UNIT_SH_SHUNIT2}"
