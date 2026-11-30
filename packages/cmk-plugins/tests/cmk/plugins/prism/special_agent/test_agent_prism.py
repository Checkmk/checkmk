# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Tests for agent_prism connection error handling.

Regression tests for crash group 3603: RemoteDisconnected was not caught
because the old urllib-based request helper let it propagate.  The agent was
rewritten to use the requests library; requests wraps RemoteDisconnected inside
requests.exceptions.ConnectionError, which agent_prism_main now catches
explicitly and returns exit code 1 instead of crashing.
"""

from unittest.mock import patch

import pytest
import requests

from cmk.plugins.prism.special_agent.agent_prism import agent_prism_main, parse_arguments


@pytest.mark.parametrize(
    "connection_error",
    [
        requests.exceptions.ConnectionError("Remote end closed connection without response"),
        requests.exceptions.ReadTimeout("timed out"),
    ],
    ids=["ConnectionError", "ReadTimeout"],
)
def test_agent_prism_main_handles_connection_errors_gracefully(
    connection_error: Exception,
) -> None:
    """agent_prism_main must return 1 (not crash) when the Prism gateway is unreachable.

    Before the fix the agent used urllib which raised RemoteDisconnected directly.
    After the fix requests wraps it as ConnectionError, which is caught in
    agent_prism_main's except clause.
    """
    args = parse_arguments(
        ["--server", "prism.example.com", "--username", "admin", "--password", "secret"]
    )
    with patch(
        "cmk.plugins.prism.special_agent.agent_prism.fetch_from_gateway",
        side_effect=connection_error,
    ):
        result = agent_prism_main(args)

    assert result == 1
