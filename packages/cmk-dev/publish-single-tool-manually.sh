#!/usr/bin/env bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
#
# Publishes one cmk-dev tool by hand: builds its wheel from a commit and
# uploads it after a confirmation. For now only cmk-up is on PyPI (ADR-0008).
# Wheels only: plain `uv build` fails on the sdist.
#
#   packages/cmk-dev/publish-single-tool-manually.sh <module> [<commit>] [<uv publish options>]
#
#   <module>  cmk_up, cmk_components, gmine or incubator
#   <commit>  default HEAD
#
# The token comes from UV_PUBLISH_TOKEN or --token. Rehearse on TestPyPI:
#   packages/cmk-dev/publish-single-tool-manually.sh cmk_up HEAD \
#       --publish-url https://test.pypi.org/legacy/

set -o errexit -o nounset -o pipefail

module=${1:?usage: $0 <module> [<commit>] [<uv publish options>]}
commit=${2:-HEAD}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Only what is committed: pdm-backend would take untracked files, too.
mkdir "$tmp/src"
git archive "$commit:packages/cmk-dev" | tar -x -C "$tmp/src"
uv build --quiet --wheel "$tmp/src/$module" --out-dir "$tmp/dist"
wheel=$(echo "$tmp"/dist/*.whl)

unzip -l "$wheel"
git log -1 --format="commit: %h %s" "$commit"
git merge-base --is-ancestor "$commit" origin/master || echo "WARNING: $commit is not on origin/master"
read -r -p "Upload ${wheel##*/}? [y/N] " answer
[[ $answer == y ]] || exit 1
uv publish "${@:3}" "$wheel"
