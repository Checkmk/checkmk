#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
# Bound concurrent Python checks on small clusters using Nagios' native setting.
timing="/omd/sites/$CMK_SITE_ID/etc/nagios/nagios.d/timing.cfg"
sed -i "s/^max_concurrent_checks=.*/max_concurrent_checks=$CMK_MAX_CONCURRENT_CHECKS/" "$timing"
# Keep credentials out of crontab and command arguments; the Secret is mounted read-only.
if [[ ${CMK_INVENTORY_ENABLED:-false} == true ]]; then
    printf '*/%s * * * * root env CMK_SITE_ID=%s CMK_CLUSTER_NAME=%s CMK_API_PASSWORD_FILE=/var/run/checkmk-admin/password CMK_PRUNE_AFTER_HOURS=%s CMK_INCLUDE_TERMINAL_PODS=%s /usr/bin/python3 /opt/checkmk-kubernetes/bootstrap.py >> /omd/sites/%s/var/log/kubernetes-inventory.log 2>&1\n' \
        "$CMK_INVENTORY_INTERVAL" "$CMK_SITE_ID" "$CMK_CLUSTER_NAME" \
        "$CMK_PRUNE_AFTER_HOURS" "$CMK_INCLUDE_TERMINAL_PODS" "$CMK_SITE_ID" >/etc/cron.d/checkmk-inventory
    chmod 600 /etc/cron.d/checkmk-inventory
else
    rm -f /etc/cron.d/checkmk-inventory
fi
