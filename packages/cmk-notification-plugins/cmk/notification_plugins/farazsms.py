#!/usr/bin/env python3
# Copyright (C) 2027 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
import sys
from collections.abc import Mapping

import requests

from cmk.notification_plugins.utils import (
    collect_context,
    get_password_from_env_or_context,
    get_sms_message_from_context,
)
from cmk.utils.http_proxy_config import deserialize_http_proxy_config

_URL = "https://api.farazsms.com/ws/v1/sms/simple"


def _recipient(number: str) -> str:
    """Normalize an Iranian mobile number to the format required by Faraz SMS."""
    number = re.sub(r"[\s()\-]", "", number)
    for prefix in ("+98", "0098", "98"):
        if number.startswith(prefix):
            number = "0" + number[len(prefix) :]
            break
    if not re.fullmatch(r"09[0-9]{9}", number):
        raise ValueError("Missing or invalid Iranian mobile number in the contact's pager field")
    return number


def main() -> int:
    """Send the current notification as an SMS through Faraz SMS."""
    context = collect_context()
    try:
        key = (
            get_password_from_env_or_context(key="PARAMETER_PASSWORD", context=context)
            if any(k.startswith("PARAMETER_PASSWORD") for k in context)
            else ""
        )
        if not key:
            raise ValueError("Missing Faraz SMS API key")
        line = context.get("PARAMETER_LINE_NUMBER", "").strip()
        if not re.fullmatch(r"[0-9]+", line):
            raise ValueError("Missing or invalid Faraz SMS sender line")
        recipient = _recipient(context.get("CONTACTPAGER", ""))
        message = get_sms_message_from_context(context).strip()
        if context.get("NOTIFICATIONTYPE") not in (
            "PROBLEM",
            "RECOVERY",
            "ACKNOWLEDGEMENT",
            "CUSTOM",
        ) and not context.get("NOTIFICATIONTYPE", "").startswith(("FLAP", "DOWNTIME")):
            message += " " + context.get("NOTIFICATIONTYPE", "")
    except (ValueError, KeyError) as e:
        sys.stderr.write("%s\n" % e)
        return 2

    try:
        response = requests.post(
            _URL,
            json={
                "text": message,
                "recipients": [recipient],
                "line_number": line,
                "number_format": "english",
            },
            headers={"Api-Key": key, "Accept": "application/json"},
            proxies=deserialize_http_proxy_config(
                context.get("PARAMETER_PROXY_URL")
            ).to_requests_proxies(),
            verify="PARAMETER_IGNORE_SSL" not in context,
            timeout=30,
            allow_redirects=False,
        )
    except requests.exceptions.RequestException as e:
        sys.stderr.write("Error sending SMS via Faraz SMS (%s)\n" % type(e).__name__)
        return 1

    if not 200 <= response.status_code < 300:
        sys.stderr.write("Faraz SMS returned HTTP status %d\n" % response.status_code)
        return 1 if response.status_code >= 500 or response.status_code == 429 else 2

    try:
        result = response.json()
    except ValueError:
        sys.stderr.write("Faraz SMS returned an invalid JSON response\n")
        return 2
    if not isinstance(result, dict) or result.get("status") != "success":
        detail = result.get("message", "") if isinstance(result, Mapping) else ""
        sys.stderr.write("Faraz SMS did not accept the message: %s\n" % detail)
        return 2
    data = result.get("data")
    if isinstance(data, dict) and data.get("status") in (
        "insufficient-balance",
        "cancelled",
        "rejected",
    ):
        sys.stderr.write("Faraz SMS message status: %s\n" % data["status"])
        return 2
    sys.stdout.write("Notification successfully sent via Faraz SMS.\n")
    return 0
