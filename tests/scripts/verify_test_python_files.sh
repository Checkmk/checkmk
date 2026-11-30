#!/bin/bash
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
#
# this script compares the findings of
#  * tests/code_quality/test_python_extensions.py
#  * scripts/find-python-files --with-packages, which searches fewer directories, limited to the
#    files git tracks and without those the test's checker sorts out before reading them,
# and lists differences.
# It is used to verify, that test_python_extensions.py at least finds the same as the sh version.
relative_paths() {
    # Prints the paths read from stdin relative to the directory $1, which only goes at the start.
    local path
    while IFS= read -r path; do
        printf '%s\n' "${path#"$1/"}"
    done
}

checkout_top() {
    # The checkout this script lives in, two levels up. Git is asked from there, because with
    # GIT_DIR set, e.g. in git rebase -x or a hook of a linked worktree, it takes the directory it
    # runs in for the top.
    git -C "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." rev-parse --show-toplevel
}

main() {
    set -e
    top=$(checkout_top)
    cd "$top"
    echo "verification of tests/code_quality/test_python_extensions.py and scripts/find-python-files"

    out_dir=$(mktemp -d)
    trap 'rm -rf "$out_dir"' EXIT

    # Run the pytest version, which writes its findings to RESULTS_FILE, as in CI
    pytest_results="$out_dir/pytest_results.txt"
    bazel test //tests/code_quality:python_extensions \
        --test_env=RESULTS_FILE="$pytest_results" >"$out_dir/bazel.log" 2>&1 || true
    # The test writes a summary either way, so an empty file means that it didn't run or crashed.
    if [ ! -s "$pytest_results" ]; then
        echo "//tests/code_quality:python_extensions wrote no results. Bazel's output ends with:" >&2
        tail -n 60 "$out_dir/bazel.log" >&2
        exit 1
    fi
    test_py_output=$(grep "^ -- " "$pytest_results" | sed 's/^ -- //' | sort)
    grep . <<<"$test_py_output" >"$out_dir/out_test_py.txt" || true

    # Run the shell script version and keep its tracked findings, with paths relative to the
    # repository, without what the test's checker sorts out by suffix or as a known violation.
    found=$(scripts/find-python-files --with-packages)
    real_top=$(pwd -P)
    tracked=$(grep -F -x -f <(git ls-files -z | tr '\0' '\n') <(relative_paths "$real_top" <<<"$found") || true)
    # Not in a pipeline, so that set -e stops the script if the checker can't be loaded.
    script_sh_output=$(python3 -B -c '
import importlib.util
import re
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "checker", "packages/cmk-repo-checks/cmk/repo_checks/python_extension_checker.py"
)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)
for name in sys.stdin.read().splitlines():
    if not name or Path(name).suffix in checker.PYTHON_SUFFIXES + checker.IGNORE_SUFFIXES:
        continue
    if not any(re.match(pattern, name) for pattern in checker.KNOWN_VIOLATIONS):
        print(name)
' <<<"$tracked")
    script_sh_output=$(sort <<<"$script_sh_output")
    grep . <<<"$script_sh_output" >"$out_dir/out_script_sh.txt" || true

    # Summarize
    count1=$(grep -c . <<<"$test_py_output" || true)
    count2=$(grep -c . <<<"$script_sh_output" || true)

    echo "Summary of Outputs:"
    echo "Command 1 (pytest ...): $count1 files"
    echo "Command 2 (scripts/find-python-files ...): $count2 files"
    echo

    # Display diff between outputs
    echo "Diff between outputs:"
    echo "scripts/find-python-files                                     | tests/code_quality/test_python_extensions.py"
    echo "--------------------------------------------------------------x---------------------------------------------"
    diff --side-by-side --suppress-common-lines "$out_dir/out_script_sh.txt" "$out_dir/out_test_py.txt"
}

[ -n "${MK_SOURCE_ONLY}" ] || main "$@"
