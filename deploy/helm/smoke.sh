#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
if (($# != 2)); then
    echo 'Usage: deploy/helm/smoke.sh NAMESPACE RELEASE' >&2
    echo 'Deletes the Checkmk pod to verify recovery. Site data remains on its PVC.' >&2
    exit 2
fi
namespace=$1
release=$2
pod="$release-server-0"
helm test "$release" -n "$namespace" --logs --timeout 5m
marker="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
# The remote shell expands $1 inside the container.
# shellcheck disable=SC2016
kubectl -n "$namespace" exec "$pod" -- sh -c 'printf %s "$1" > /omd/sites/.helm-smoke-marker' sh "$marker"
kubectl -n "$namespace" delete pod "$pod" --wait=true
kubectl -n "$namespace" rollout status "statefulset/$release-server" --timeout=10m
actual=$(kubectl -n "$namespace" exec "$pod" -- cat /omd/sites/.helm-smoke-marker)
if [[ $actual != "$marker" ]]; then
    echo 'Persistent site data did not survive pod replacement' >&2
    exit 1
fi
kubectl -n "$namespace" exec "$pod" -- rm /omd/sites/.helm-smoke-marker
helm test "$release" -n "$namespace" --logs --timeout 5m
echo 'Service access and persistent storage survive pod replacement.'
