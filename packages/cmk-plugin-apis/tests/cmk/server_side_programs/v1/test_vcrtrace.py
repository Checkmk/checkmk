#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import argparse
import atexit
import gzip
import io
import sys
import threading
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import chdir
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override
from unittest.mock import patch

import pytest
import yaml

from cmk.server_side_programs.v1 import vcrtrace
from cmk.server_side_programs.v1._vcrtrace import _check_path

ALLOWDIR = "tmp/check_mk/debug"


@pytest.fixture(name="mocked_home")
def _mocked_home(tmp_path: Path) -> Iterator[Path]:
    with patch("os.environ", {"HOME": str(tmp_path)}):
        yield tmp_path


def test_check_path_relative_ok(mocked_home: Path) -> None:
    (mocked_home / ALLOWDIR).mkdir(parents=True, exist_ok=True)
    with chdir(mocked_home):
        _check_path(f"{ALLOWDIR}/foo")


def test_check_path_relative_missing(mocked_home: Path) -> None:
    with chdir(mocked_home), pytest.raises(NotADirectoryError):
        _check_path(f"{ALLOWDIR}/foo")


def test_check_path_relative_too_far_down(mocked_home: Path) -> None:
    (mocked_home / ALLOWDIR).mkdir(parents=True, exist_ok=True)
    with chdir(mocked_home / "tmp"), pytest.raises(ValueError):
        _check_path(f"{ALLOWDIR}/foo")


def test_check_path_relative_too_far_up(mocked_home: Path) -> None:
    (mocked_home / ALLOWDIR).mkdir(parents=True, exist_ok=True)
    with chdir(mocked_home / ".."), pytest.raises(ValueError):
        _check_path(f"{ALLOWDIR}/foo")


def test_check_path_absolute_ok(mocked_home: Path) -> None:
    (mocked_home / ALLOWDIR).mkdir(parents=True, exist_ok=True)
    _check_path(str(mocked_home / f"{ALLOWDIR}/foo"))


def test_check_path_absolute_missing(mocked_home: Path) -> None:
    with pytest.raises(NotADirectoryError):
        _check_path(str(mocked_home / f"{ALLOWDIR}/foo"))


def test_check_path_absolute_invalid(mocked_home: Path) -> None:
    (mocked_home / ALLOWDIR).mkdir(parents=True, exist_ok=True)
    with chdir(mocked_home / "tmp"), pytest.raises(ValueError):
        _check_path(str(mocked_home / "something/else/foo"))


def test_check_path_existing_file_allowed(mocked_home: Path) -> None:
    """Existing trace files are allowed for replay mode."""
    trace_file = mocked_home / ALLOWDIR / "trace.txt"
    trace_file.parent.mkdir(parents=True, exist_ok=True)
    trace_file.touch()
    _check_path(str(trace_file))  # should not raise


class _Terminal(io.StringIO):
    @override
    def isatty(self) -> bool:
        return True


_SECRET_BODY = b'{"Secret": "s3cr3t"}'


class _SecretHandler(BaseHTTPRequestHandler):
    @override
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        compressed = self.path == "/gzip"
        body = gzip.compress(_SECRET_BODY) if compressed else _SECRET_BODY
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(name="server_url")
def _server_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SecretHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()


def _record_trace(monkeypatch: pytest.MonkeyPatch, trace_file: Path, url: str) -> str:
    exit_handlers: list[Callable[[None, None, None], object]] = []
    monkeypatch.setattr(sys, "stdin", _Terminal())
    monkeypatch.setattr(atexit, "register", exit_handlers.append)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--vcrtrace",
        action=vcrtrace(filter_response_body=lambda b: b.replace(b"s3cr3t", b"****")),
    )
    trace_file.parent.mkdir(parents=True)

    parser.parse_args(["--vcrtrace", str(trace_file)])
    try:
        # urllib does not decode gzip itself, so vcrpy sees the compressed body.
        with urllib.request.urlopen(url, timeout=5) as response:
            response.read()
    finally:
        for handler in exit_handlers:
            handler(None, None, None)
    return trace_file.read_text()


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("/plain", id="plain body -> secret filtered"),
        pytest.param("/gzip", id="gzip body -> decoded, secret filtered"),
    ],
)
def test_vcrtrace_records_filtered_response_body(
    mocked_home: Path, server_url: str, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    trace = _record_trace(monkeypatch, mocked_home / ALLOWDIR / "trace.yaml", server_url + path)

    assert '{"Secret": "****"}' in trace


def test_vcrtrace_records_content_length_of_filtered_body(
    mocked_home: Path, server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = _record_trace(monkeypatch, mocked_home / ALLOWDIR / "trace.yaml", server_url + "/plain")

    response = yaml.safe_load(trace)["interactions"][0]["response"]
    assert response["headers"]["Content-Length"] == [str(len(response["body"]["string"]))]
