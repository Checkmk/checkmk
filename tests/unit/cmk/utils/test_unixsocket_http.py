#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import select
import socket
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import requests

from cmk.utils.unixsocket_http import ConnectRetries, make_session

_BASE_URL = "http://localhost/"
_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
_NO_RESPONSE = b""


@pytest.fixture(name="socket_path")
def fixture_socket_path() -> Iterator[Path]:
    # Unix socket paths are limited to ~108 bytes, which pytest's tmp_path may exceed.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        yield Path(directory) / "server.sock"


@pytest.fixture(name="server")
def fixture_server() -> Iterator[socket.socket]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        yield server


def _serve_one_request(server: socket.socket, response: bytes) -> threading.Thread:
    def serve() -> None:
        connection, _address = server.accept()
        with connection, connection.makefile("rb") as request:
            while request.readline() not in (b"\r\n", b""):
                pass
            connection.sendall(response)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return thread


def _has_pending_connection(server: socket.socket) -> bool:
    readable, _writable, _errors = select.select([server], [], [], 0)
    return bool(readable)


def test_request_reaches_server_whose_socket_appears_late(
    socket_path: Path, server: socket.socket
) -> None:
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            server.bind(str(socket_path))
            server.listen()
            _serve_one_request(server, _OK)

    session = make_session(
        socket_path, _BASE_URL, connect_retries=ConnectRetries(count=5, interval=1, sleep=sleep)
    )

    response = session.get(_BASE_URL, timeout=5)

    assert response.text == "ok"


def test_request_reaches_server_that_refuses_connections_at_first(
    socket_path: Path, server: socket.socket
) -> None:
    server.bind(str(socket_path))
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            server.listen()
            _serve_one_request(server, _OK)

    session = make_session(
        socket_path, _BASE_URL, connect_retries=ConnectRetries(count=5, interval=1, sleep=sleep)
    )

    response = session.get(_BASE_URL, timeout=5)

    assert response.text == "ok"


def test_connecting_gives_up_after_the_configured_retries(socket_path: Path) -> None:
    waits: list[float] = []
    session = make_session(
        socket_path,
        _BASE_URL,
        connect_retries=ConnectRetries(count=3, interval=1, sleep=waits.append),
    )

    with pytest.raises(requests.ConnectionError, match="FileNotFoundError"):
        session.get(_BASE_URL, timeout=5)

    assert waits == [1, 1, 1]


def test_request_is_not_repeated_when_connection_drops(
    socket_path: Path, server: socket.socket
) -> None:
    server.bind(str(socket_path))
    server.listen()
    serving = _serve_one_request(server, _NO_RESPONSE)
    session = make_session(
        socket_path,
        _BASE_URL,
        connect_retries=ConnectRetries(count=3, interval=1, sleep=lambda _seconds: None),
    )

    with pytest.raises(requests.ConnectionError):
        session.get(_BASE_URL, timeout=5)

    serving.join()
    assert not _has_pending_connection(server)
