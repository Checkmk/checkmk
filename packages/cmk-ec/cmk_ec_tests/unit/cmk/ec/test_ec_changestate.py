#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""EC CHANGESTATE methods with one or more event IDs"""

import pytest

import cmk.ec.export as ec
from cmk.ccc.hostaddress import HostName
from cmk.ec.main import EventStatus, StatusServer
from cmk.ec.query import MKClientError
from cmk_ec_tests.unit.helpers import FakeStatusSocket, new_event


def test_changestate_of_nonexistent_event(status_server: StatusServer) -> None:
    """Exception on nonexistent event ID"""

    s = FakeStatusSocket(b"COMMAND CHANGESTATE;1;testuser;2")

    with pytest.raises(MKClientError) as excinfo:
        status_server.handle_client(s, True, "127.0.0.1")

    assert "No event with id 1" in str(excinfo.value)


def test_change_event_state(event_status: EventStatus, status_server: StatusServer) -> None:
    """Changestate 1 event."""
    event = ec.Event(
        host=HostName("ABC1"),
        text="not important",
        core_host=HostName("ABC"),
    )
    event_status.new_event(new_event(event))
    assert len(event_status.events()) == 1

    s = FakeStatusSocket(b"COMMAND CHANGESTATE;1;testuser;2")
    status_server.handle_client(s, True, "127.0.0.1")

    assert event_status.events()[0]["state"] == 2


def test_changetestate_of_multiple_events(
    event_status: EventStatus, status_server: StatusServer
) -> None:
    """Changestate event list."""
    events: list[ec.Event] = [
        {
            "host": HostName("ABC1"),
            "text": "event1 text",
            "core_host": HostName("ABC"),
        },
        {
            "host": HostName("ABC2"),
            "text": "event2 text",
            "core_host": HostName("ABC"),
        },
    ]
    for event in events:
        event_status.new_event(new_event(event))

    assert len(event_status.events()) == 2

    s = FakeStatusSocket(b"COMMAND CHANGESTATE;1,2;testuser;2")
    status_server.handle_client(s, True, "127.0.0.1")

    assert event_status.events()[0]["state"] == 2
    assert event_status.events()[1]["state"] == 2


def test_changestate_of_partially_existing_multiple_events(
    event_status: EventStatus, status_server: StatusServer
) -> None:
    """Event list with a missing ID still changes the state of the existing event IDs"""
    events: list[ec.Event] = [
        {
            "host": HostName("ABC1"),
            "text": "event1 text",
            "core_host": HostName("ABC"),
        },
        {
            "host": HostName("ABC2"),
            "text": "event2 text",
            "core_host": HostName("ABC"),
        },
    ]
    for event in events:
        event_status.new_event(new_event(event))

    assert len(event_status.events()) == 2

    s = FakeStatusSocket(b"COMMAND DELETE;2;testuser")
    status_server.handle_client(s, True, "127.0.0.1")

    s = FakeStatusSocket(b"COMMAND CHANGESTATE;1,2;testuser;3")

    with pytest.raises(MKClientError):
        status_server.handle_client(s, True, "127.0.0.1")

    assert event_status.events()[0]["state"] == 3


@pytest.mark.parametrize(
    "state",
    [
        pytest.param("4", id="too big"),
        pytest.param("-1", id="negative"),
        pytest.param("x", id="no number"),
        pytest.param("", id="empty"),
        pytest.param(" 1", id="leading space"),
        pytest.param("+1", id="sign"),
    ],
)
def test_invalid_state_is_rejected_without_changing_the_event(
    event_status: EventStatus, status_server: StatusServer, state: str
) -> None:
    event_status.new_event(new_event(ec.Event(host=HostName("ABC1"), text="event text", state=1)))
    s = FakeStatusSocket(f"COMMAND CHANGESTATE;1;testuser;{state}".encode())

    with pytest.raises(MKClientError, match="Invalid state"):
        status_server.handle_client(s, True, "127.0.0.1")

    assert event_status.events()[0]["state"] == 1
