#!/usr/bin/env python3
# Copyright (C) 2027 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Callable, Mapping

import pytest
import requests
import responses

from cmk.notification_plugins.farazsms import main
from cmk.testlib.notification_plugins import explicit_password

URL = "https://api.farazsms.com/ws/v1/sms/simple"
CONTEXT = {
    **explicit_password("PARAMETER_PASSWORD", "test-key"),
    "PARAMETER_LINE_NUMBER": "3000505",
    "WHAT": "HOST",
    "NOTIFICATIONTYPE": "PROBLEM",
    "HOSTNAME": "myhost",
    "HOSTSTATE": "DOWN",
    "CONTACTPAGER": "+98 912 000 0000",
}


@pytest.mark.parametrize(
    "number", ["09120000000", "+989120000000", "00989120000000", "989120000000"]
)
@responses.activate
def test_send(notify_context: Callable[[Mapping[str, str]], None], number: str) -> None:
    responses.post(
        URL,
        json={"status": "success", "message": "", "data": {"id": 1, "status": "in-queue"}},
    )
    notify_context({**CONTEXT, "CONTACTPAGER": number})
    assert main() == 0
    request = responses.calls[0].request
    assert request.headers["Api-Key"] == "test-key"
    assert isinstance(request.body, bytes)
    assert json.loads(request.body) == {
        "text": "myhost is DOWN",
        "recipients": ["09120000000"],
        "line_number": "3000505",
        "number_format": "english",
    }


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (400, '{"status":"error"}', 2),
        (401, '{"status":"error"}', 2),
        (429, '{"status":"error"}', 1),
        (503, "unavailable", 1),
        (200, "invalid", 2),
        (200, "[]", 2),
        (200, '{"status":"error","message":"failed"}', 2),
        (200, '{"status":"success","data":{"id":1,"status":"insufficient-balance"}}', 2),
    ],
)
@responses.activate
def test_api_errors(
    notify_context: Callable[[Mapping[str, str]], None],
    status: int,
    body: str,
    expected: int,
) -> None:
    responses.post(URL, status=status, body=body)
    notify_context(CONTEXT)
    assert main() == expected


@pytest.mark.parametrize(
    "change",
    [
        {"CONTACTPAGER": ""},
        {"CONTACTPAGER": "+491701234"},
        {"PARAMETER_LINE_NUMBER": ""},
        {
            "PARAMETER_PASSWORD_1": "cmk_postprocessed",
            "PARAMETER_PASSWORD_2": "explicit_password",
            "PARAMETER_PASSWORD_3_2": "",
        },
    ],
)
@responses.activate
def test_invalid_configuration(
    notify_context: Callable[[Mapping[str, str]], None], change: Mapping[str, str]
) -> None:
    notify_context({**CONTEXT, **change})
    assert main() == 2
    assert not responses.calls


@responses.activate
def test_network_error(notify_context: Callable[[Mapping[str, str]], None]) -> None:
    responses.post(URL, body=requests.exceptions.Timeout())
    notify_context(CONTEXT)
    assert main() == 1
