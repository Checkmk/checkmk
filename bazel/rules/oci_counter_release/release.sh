#!/usr/bin/env bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
#
# Pushes an image and gives it the next version tag of a counter. See README.md.

set -o errexit -o nounset -o pipefail

usage() {
    echo "usage: $0 <crane> <digest_file> <push> --repository <repository>" >&2
    exit 2
}

[ "$#" -ge 3 ] || usage

crane="$1"
digest_file="$2"
push="$3"
shift 3

# The last --repository counts, so the command line can replace the one of the rule.
repository=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --repository)
            [ "$#" -ge 2 ] || usage
            repository="$2"
            shift 2
            ;;
        --repository=*)
            repository="${1#--repository=}"
            shift
            ;;
        *)
            usage
            ;;
    esac
done

[ -n "$repository" ] || usage

digest="$(<"$digest_file")"

# The push creates the repository, so each error of the tag list is a real error.
"$push" --repository "$repository"

# A version is three numbers without leading zeros. sed, not grep: no match is no error.
number='(0|[1-9][0-9]*)'
last="$("$crane" ls "$repository" |
    sed -n -E "/^$number\.$number\.$number\$/p" |
    sort -t . -k 1,1n -k 2,2n -k 3,3n |
    tail -n 1)"

if [ -n "$last" ]; then
    # A separate command: a read error must stop the script and not count as a new image.
    last_digest="$("$crane" digest "$repository:$last")"
    if [ "$last_digest" = "$digest" ]; then
        echo "The image did not change. It is $repository:$last"
        exit 0
    fi
    next="${last%.*}.$((${last##*.} + 1))"
else
    next="1.0.1"
fi

"$crane" tag "$repository@$digest" "$next"
echo "The new version is $repository:$next"
