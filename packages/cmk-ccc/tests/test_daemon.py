#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import signal
from collections.abc import Iterator
from pathlib import Path

import pytest

from cmk.ccc import daemon, fileio
from cmk.ccc.exceptions import MKGeneralException


@pytest.fixture
def cleanup_locks() -> Iterator[None]:
    yield
    fileio.release_all_locks()


@pytest.mark.usefixtures("cleanup_locks")
def test_pid_file_lock_context_manager(tmp_path: Path) -> None:
    pid_file = tmp_path / "test.pid"
    assert not fileio.have_lock(pid_file)

    with daemon.pid_file_lock(pid_file):
        assert fileio.have_lock(pid_file)
    assert not fileio.have_lock(pid_file)


@pytest.mark.usefixtures("cleanup_locks")
def test_pid_file_lock_context_manager_exception(tmp_path: Path) -> None:
    pid_file = tmp_path / "test.pid"
    assert not fileio.have_lock(pid_file)

    try:
        with daemon.pid_file_lock(pid_file):
            assert fileio.have_lock(pid_file)
            raise MKGeneralException("bla")
    except MKGeneralException:
        pass
    assert not fileio.have_lock(pid_file)


def test_signal_recorder_hands_out_each_signal_once_in_order() -> None:
    recorder = daemon.SignalRecorder()
    recorder(signal.SIGHUP, None)
    recorder(signal.SIGTERM, None)

    assert list(recorder.take()) == [signal.SIGHUP, signal.SIGTERM]
    assert not list(recorder.take())


def test_signal_recorder_keeps_the_signals_not_taken_yet() -> None:
    recorder = daemon.SignalRecorder()
    recorder(signal.SIGUSR2, None)
    recorder(signal.SIGTERM, None)

    next(recorder.take())

    assert list(recorder.take()) == [signal.SIGTERM]


def test_signal_recorder_shows_the_signals_without_taking_them() -> None:
    recorder = daemon.SignalRecorder()
    recorder(signal.SIGHUP, None)
    recorder(signal.SIGTERM, None)

    assert recorder.recorded() == (signal.SIGHUP, signal.SIGTERM)
    assert list(recorder.take()) == [signal.SIGHUP, signal.SIGTERM]
