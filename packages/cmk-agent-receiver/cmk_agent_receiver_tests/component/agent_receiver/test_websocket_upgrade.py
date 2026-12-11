#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import importlib.util
from collections.abc import Iterator
from http import HTTPStatus

import pytest

from cmk.testlib.agent_receiver.builder import AgentReceiverSite
from cmk.testlib.agent_receiver.runner import AgentReceiverRunner

_WEBSOCKET_UPGRADE = {
    "Connection": "Upgrade",
    "Upgrade": "websocket",
    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
    "Sec-WebSocket-Version": "13",
}


@pytest.fixture
def ar_runner(ar_site: AgentReceiverSite) -> Iterator[AgentReceiverRunner]:
    runner = AgentReceiverRunner(ar_site)
    with runner.running():
        runner.wait_for_running()
        yield runner


def test_a_request_asking_for_a_websocket_is_answered_as_plain_http(
    ar_runner: AgentReceiverRunner, ar_site: AgentReceiverSite
) -> None:
    assert importlib.util.find_spec("websockets") is not None, (
        "websockets must be installed, or this test passes whatever the worker's ws setting is"
    )

    with ar_runner.http_client() as client:
        response = client.get(
            f"/{ar_site.config.site_name}/agent-receiver/openapi.json",
            headers=_WEBSOCKET_UPGRADE,
        )

    assert response.status_code == HTTPStatus.OK, response.text
