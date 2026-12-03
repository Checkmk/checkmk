#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
service_account=/var/run/secrets/kubernetes.io/serviceaccount
export REQUESTS_CA_BUNDLE="$service_account/ca.crt"
exec "$OMD_ROOT/share/check_mk/agents/special/agent_kube" \
    --cluster "$CMK_CLUSTER_NAME" \
    --kubernetes-cluster-hostname "kubernetes-$CMK_CLUSTER_NAME" \
    --token "$(cat "$service_account/token")" \
    --api-server-endpoint https://kubernetes.default.svc \
    --api-server-proxy NO_PROXY --verify-cert-api \
    --monitored-objects nodes namespaces pods deployments daemonsets statefulsets
