#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The site behind the agent receiver, answering as fast as a site can.

Both agent-update endpoints of the receiver forward to the internal REST API of their own
site and hand its answer back, so a slow site would be what a measurement measures. This
stub answers from memory on one event loop: no thread per connection, no parsing beyond
the request line and the content length, and the agent package built once at start.
"""

import asyncio
import json
import threading
from http import HTTPStatus
from typing import Final, final

_STATUS_ENDPOINT_SUFFIX: Final = "/actions/status/invoke"
_DOWNLOAD_ENDPOINT_SUFFIX: Final = "/actions/download/invoke"

#: Connections the stub may have waiting to be accepted. The receiver opens one per
#: request it forwards, so a measurement of a thousand requests arrives as a thousand
#: connections at once, and a smaller queue would make the stub the limit.
_BACKLOG: Final = 4096

#: What the site answers a status request with: an agent is available, and this is its hash.
#: The signature is a placeholder - the receiver passes the answer through without reading it.
STATUS_ANSWER: Final[dict[str, object]] = {
    "target_agent": {
        "aghash": "0123456789abcdef",
        "signatures": [{"certificate": "<PEM>", "signature": "c2lnbmF0dXJl"}],
    }
}


def agent_package(size_bytes: int) -> bytes:
    """An agent package of `size_bytes`, incompressible enough to stay that size on the wire."""
    return bytes(range(256)) * (size_bytes // 256) + bytes(size_bytes % 256)


@final
class SiteStub:
    """A minimal HTTP/1.1 server for the two internal REST calls of the agent receiver."""

    def __init__(self, package: bytes) -> None:
        self._package: Final = package
        self._status_body: Final = json.dumps(STATUS_ANSWER).encode()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._port = 0

    @property
    def port(self) -> int:
        if not self._port:
            raise RuntimeError("not started")
        return self._port

    def start(self) -> None:
        started = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(started,), daemon=True)
        self._thread.start()
        if not started.wait(timeout=30.0):
            raise RuntimeError("site stub did not come up")

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=30.0)
        self._loop = None
        self._thread = None

    def _run(self, started: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        server = loop.run_until_complete(
            asyncio.start_server(self._serve, "127.0.0.1", 0, backlog=_BACKLOG)
        )
        self._port = int(server.sockets[0].getsockname()[1])
        started.set()
        try:
            loop.run_forever()
        finally:
            server.close()
            loop.run_until_complete(server.wait_closed())
            loop.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                request_line, content_length = await self._read_head(reader)
                if content_length:
                    await reader.readexactly(content_length)
                writer.write(self._answer(request_line.split()[1].decode()))
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError:
            pass
        finally:
            writer.close()

    @staticmethod
    async def _read_head(reader: asyncio.StreamReader) -> tuple[bytes, int]:
        head = await reader.readuntil(b"\r\n\r\n")
        request_line, _, header_block = head.partition(b"\r\n")
        content_length = 0
        for line in header_block.split(b"\r\n"):
            name, _, value = line.partition(b":")
            if name.strip().lower() == b"content-length":
                content_length = int(value)
        return request_line, content_length

    def _answer(self, target: str) -> bytes:
        if target.endswith(_DOWNLOAD_ENDPOINT_SUFFIX):
            return _response(self._package, "application/octet-stream")
        if target.endswith(_STATUS_ENDPOINT_SUFFIX):
            return _response(self._status_body, "application/json")
        return _response(b'{"title": "not found"}', "application/json", HTTPStatus.NOT_FOUND)


def _response(body: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> bytes:
    head = (
        f"HTTP/1.1 {status.value} {status.phrase}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: keep-alive\r\n\r\n"
    )
    return head.encode() + body
