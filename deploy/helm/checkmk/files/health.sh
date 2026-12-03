#!/bin/bash
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
set -euo pipefail
if [[ -f /omd/sites/.checkmk-maintenance ]]; then
    [[ ${1:-ready} == live ]]
    exit $?
fi
omd status "$CMK_SITE_ID" nagios >/dev/null
omd status "$CMK_SITE_ID" apache >/dev/null
if [[ ${1:-ready} == ready ]]; then
    exec python3 -c 'import os, urllib.request
url = "http://127.0.0.1:5000/" + os.environ["CMK_SITE_ID"] + "/check_mk/login.py"
with urllib.request.urlopen(url, timeout=3) as response:
    if response.status != 200:
        raise SystemExit(1)'
fi
