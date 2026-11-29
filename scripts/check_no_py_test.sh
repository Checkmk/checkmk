#!/usr/bin/env bash

# Direct use of py_test in BUILD files is forbidden — use the py_cmk_test
# macro from //bazel/rules:py_cmk_test.bzl instead, which enforces the
# standard Checkmk pytest defaults.
#
# Two patterns are needed to catch all direct usages:
# - the quoted "py_test" load symbol, which also catches aliased and
#   multi-line load statements
# - a bare py_test( call site, since Bazel autoloading resolves the name
#   even without a load statement (e.g. packages/cmk-ec/BUILD used this)

current_offenders() {
    # Comments don't count, e.g. a commented-out load. git grep -z ends the path and the line
    # number with NULs and doesn't quote the path, so that any name works, and the explicit
    # options keep a git config from adding or coloring a field, or from searching submodules. --text keeps a NUL byte in a file from turning its matches into a single
    # "Binary file ... matches" line.
    local pattern='"py_test"|^[[:space:]]*py_test\('
    git grep --no-color --no-recurse-submodules -z --text --line-number --no-column -E "${pattern}" \
        -- '*BUILD' '*BUILD.bazel' |
        while IFS= read -r -d '' file && IFS= read -r -d '' _ && IFS= read -r line; do
            [[ "${line%%#*}" =~ ${pattern} ]] && printf '%s\n' "${file}"
        done | sort -u
    # git grep exits with 1 when nothing matches, and with more on fatal errors. A file that it
    # can't read only gets a warning, and the check misses it.
    ((PIPESTATUS[0] <= 1))
}

known_offenders() {
    # Deliberate exceptions that are allowed to keep using py_test directly.
    # New targets must use py_cmk_test instead of being added here.
    while [ "$1" == "--known-offender" ]; do
        echo "$2"
        shift 2
    done
}

main() {
    # sort and comm compare bytes then, whatever the caller's locale.
    export LC_ALL=C
    # git grep takes its pathspecs as globs then, whatever the caller's git variables say.
    unset GIT_GLOB_PATHSPECS GIT_NOGLOB_PATHSPECS GIT_LITERAL_PATHSPECS GIT_ICASE_PATHSPECS
    # The paths of git grep and of the known offenders are relative to the repository, whose top
    # is the parent of this script's directory. Git is asked from there, because with GIT_DIR set,
    # e.g. in git rebase -x or a hook of a linked worktree, it takes the directory it runs in for
    # the top.
    local top
    top=$(git -C "$(dirname "$(readlink -f "$0")")/.." rev-parse --show-toplevel) || exit 1
    cd "${top}" || exit 1
    current=$(current_offenders) || exit 1
    expected=$(known_offenders "$@" | sort)

    fixed=$(comm -13 <(echo "${current}") <(echo "${expected}"))
    broken=$(comm -23 <(echo "${current}") <(echo "${expected}"))

    if [ -n "${fixed}" ]; then
        echo "BUILD files no longer using py_test but still listed as exception:"
        echo "${fixed}"
    fi

    if [ -n "${broken}" ]; then
        echo "Found BUILD files using py_test directly, use py_cmk_test instead:"
        echo "${broken}"
    fi

    [ -z "${fixed}${broken}" ]
}

main "$@"
