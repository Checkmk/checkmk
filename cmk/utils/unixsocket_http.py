#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import override

from requests import Session
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool


@dataclass(frozen=True, kw_only=True)
class ConnectRetries:
    """Keep trying to reach a server that is not ready to accept connections yet.

    While a server starts or restarts, its socket may be missing or may refuse connections.
    Only such failures to connect are retried, `count` times and `interval` seconds apart.
    A failure after the connection exists is never retried: the server may already have
    processed the request.
    """

    count: int
    interval: float
    sleep: Callable[[float], None] = time.sleep


def make_session(
    socket_path: Path,
    target_base_url: str,
    *,
    connect_retries: ConnectRetries | None = None,
) -> Session:
    session = Session()
    session.trust_env = False
    session.mount(
        target_base_url,
        _LocalAdapter(socket_path, connect_retries),
    )
    return session


class _LocalConnection(HTTPConnection):
    def __init__(self, socket_path: Path, connect_retries: ConnectRetries | None) -> None:
        super().__init__("localhost")
        self._socket_path = socket_path
        self._connect_retries = connect_retries

    @override
    def connect(self) -> None:
        if (retries := self._connect_retries) is not None:
            for _ in range(retries.count):
                try:
                    self.sock = _connect(self._socket_path)
                    return
                except FileNotFoundError, ConnectionRefusedError:
                    retries.sleep(retries.interval)
        self.sock = _connect(self._socket_path)


def _connect(socket_path: Path) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(str(socket_path))
    except BaseException:
        sock.close()
        raise
    return sock


class _LocalConnectionPool(HTTPConnectionPool):
    def __init__(self, socket_path: Path, connect_retries: ConnectRetries | None) -> None:
        super().__init__("localhost")
        self._connection = _LocalConnection(socket_path, connect_retries)

    # TODO: Why does `@override` not work here?
    @override
    def _new_conn(self) -> _LocalConnection:
        return self._connection


class _LocalAdapter(HTTPAdapter):
    def __init__(self, socket_path: Path, connect_retries: ConnectRetries | None) -> None:
        super().__init__()
        self._connection_pool = _LocalConnectionPool(socket_path, connect_retries)

    @override
    def get_connection_with_tls_context(
        self,
        reques: object,
        verify: object,
        proxies: object = None,
        cert: object = None,
    ) -> _LocalConnectionPool:
        return self._connection_pool
