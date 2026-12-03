#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
if (($# != 4)); then
    echo 'Usage: recovery-test.sh SOURCE_NAMESPACE TARGET_NAMESPACE RELEASE BACKUP_DIRECTORY' >&2
    echo 'Replaces the target site after backing it up. Both releases must already be installed.' >&2
    exit 2
fi
source_namespace=$1
target_namespace=$2
release=$3
backup_directory=$4
if [[ $source_namespace == "$target_namespace" ]]; then
    echo 'Source and target namespaces must differ' >&2
    exit 2
fi
directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# Compare public REST host inventories; target credentials must match the restored site.
inventory_script='import json,os,urllib.request
site=os.environ["CMK_SITE_ID"]
request=urllib.request.Request("http://127.0.0.1:5000/"+site+"/check_mk/api/1.0/domain-types/host_config/collections/all",headers={"Authorization":"Bearer cmkadmin "+os.environ["CMK_PASSWORD"],"Accept":"application/json"})
with urllib.request.urlopen(request,timeout=60) as response:
 print(json.dumps(sorted(host["id"] for host in json.load(response)["value"])))'
expected=$(kubectl -n "$source_namespace" exec "statefulset/$release-server" -- python3 -c "$inventory_script")
"$directory/checkmk.sh" backup --namespace "$source_namespace" --release "$release" --output "$backup_directory/source"
"$directory/checkmk.sh" restore --namespace "$target_namespace" --release "$release" \
    --from "$backup_directory/source" --safety-backup "$backup_directory/target-before-restore" --replace
actual=$(kubectl -n "$target_namespace" exec "statefulset/$release-server" -- python3 -c "$inventory_script")
if [[ $expected != "$actual" ]]; then
    echo 'Recovered host inventory differs from the source' >&2
    exit 1
fi
helm test "$release" -n "$target_namespace" --logs --timeout 5m
echo 'Native backup and restore preserve the host inventory and Service access.'
