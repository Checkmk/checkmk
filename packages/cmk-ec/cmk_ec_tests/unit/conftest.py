#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import functools
import logging
import os
import threading
import time
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import pymongo
import pysnmp.debug
import pysnmp.smi.builder
import pytest

import cmk.ec.export as ec
from cmk.ccc.site import SiteId
from cmk.ec.actions import ActionRunner
from cmk.ec.config import Config
from cmk.ec.helpers import ECLock
from cmk.ec.history import History
from cmk.ec.history_file import FileHistory
from cmk.ec.history_mongo import MongoDBHistory
from cmk.ec.history_sqlite import SQLiteHistory, SQLiteSettings
from cmk.ec.main import (
    create_history_raw,
    default_slave_status_master,
    EventServer,
    EventStatus,
    make_config,
    SlaveStatus,
    StatusServer,
    StatusTableEvents,
    StatusTableHistory,
)
from cmk.ec.perfcounters import Perfcounters
from cmk.ec.settings import create_settings, Options, PortNumber
from cmk_ec_tests.unit.helpers import FakeConnection, MakeStatusServer


def pytest_configure(config: pytest.Config) -> None:
    # pysnmp loads MIB modules via runpy.run_path(), which sets their __loader__ and __spec__ to
    # None. Since Python 3.15, linecache warns about the missing __spec__.loader when formatting a
    # traceback through them, although there is no __loader__ to fall back to, either. It warns only
    # the first time it sees a file, so which test gets the warning depends on the selected tests.
    config.addinivalue_line(
        "filterwarnings", "ignore:Module globals is missing a __spec__.loader:DeprecationWarning"
    )
    _compile_pysnmp_mibs_once(config)


def _compile_pysnmp_mibs_once(config: pytest.Config) -> None:
    """Each PySNMP engine and MIB builder compiles every MIB module twice, in DirMibSource.read()
    and in runpy.run_path(), which takes most of the time of the SNMP tests. Compile each source
    once per session instead, but still run the modules like runpy.run_path() does."""

    @functools.cache
    def compiled(source: str | bytes, filename: str, mode: str) -> types.CodeType:
        return compile(source, filename, mode)

    def run_path(path_name: str, init_globals: dict[str, object]) -> dict[str, object]:
        run_globals = init_globals | {
            "__name__": "<run_path>",
            "__file__": path_name,
            "__doc__": None,
            "__loader__": None,
            "__package__": "",
            "__spec__": None,
        }
        exec(compiled(Path(path_name).read_bytes(), path_name, "exec"), run_globals)
        return run_globals

    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.setattr(pysnmp.smi.builder, "compile", compiled, raising=False)
    patch.setattr(pysnmp.smi.builder, "runpy", types.SimpleNamespace(run_path=run_path))


@pytest.fixture(name="settings")
def fixture_settings(tmp_path: Path) -> ec.Settings:
    settings = ec.Settings(paths=ec.create_paths(tmp_path), options=_options_without_arguments())
    # Like main(), make sure that the directories for the status files and the event pipe exist.
    settings.paths.status_file.value.parent.mkdir(parents=True)
    settings.paths.event_pipe.value.parent.mkdir(parents=True)
    return settings


@functools.cache
def _options_without_arguments() -> Options:
    """Parsed only once, as building the argument parser takes most of the time of the fixture"""
    return create_settings("1.2.3i45", Path("/"), ["mkeventd"]).options


@pytest.fixture(name="logger")
def fixture_logger(request: pytest.FixtureRequest) -> logging.Logger:
    """A logger of each test's own, so its configured levels don't affect other tests"""
    return logging.getLogger(f"{request.module.__name__}.{request.node.name}")


@pytest.fixture(name="lock_configuration")
def fixture_lock_configuration() -> ECLock:
    return ECLock(logging.getLogger("cmk.mkeventd.configuration"))


@pytest.fixture(name="slave_status")
def fixture_slave_status() -> SlaveStatus:
    return default_slave_status_master()


@pytest.fixture(name="config")
def fixture_config() -> Config:
    return make_config(ec.default_config())


@pytest.fixture(name="history")
def fixture_history(settings: ec.Settings, config: Config) -> FileHistory:
    history = create_history_raw(
        settings,
        config | {"archive_mode": "file"},
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
    )
    assert isinstance(history, FileHistory)
    return history


@pytest.fixture(name="history_mongo")
def fixture_history_mongo(
    settings: ec.Settings, config: Config, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MongoDBHistory]:
    """history_mongo with connection config file mocked"""

    # The history uses the database named like the site. With a database of its own, a test
    # needs no site, leaves the history of a site alone and doesn't meet other test runs.
    database = f"cmk_ec_unit_tests_{uuid.uuid4().hex}"
    monkeypatch.setenv("OMD_SITE", database)
    connection_string = os.getenv("MONGODB_CONNECTION_STRING") or ""

    connection_opts = (
        (connection_string,) if connection_string.startswith("mongodb://") else ("localhost", 27017)
    )

    with mock.patch(
        "cmk.ec.history_mongo._mongodb_local_connection_opts",
        mock.Mock(return_value=connection_opts),
    ):
        history = create_history_raw(
            settings,
            config | {"archive_mode": "mongodb"},
            logging.getLogger("cmk.mkeventd"),
            StatusTableEvents.columns,
            StatusTableHistory.columns,
        )
        assert isinstance(history, MongoDBHistory)
        yield history
        history.close()
    with pymongo.MongoClient(*connection_opts) as client:
        client.drop_database(database)


@pytest.fixture(name="history_sqlite")
def fixture_history_sqlite(settings: ec.Settings, config: Config) -> Iterator[SQLiteHistory]:
    """history_sqlite with history file path set to :memory:"""

    history = SQLiteHistory(
        SQLiteSettings.from_settings(settings, database=":memory:"),
        config | {"archive_mode": "sqlite"},
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
    )

    yield history

    history.flush()


@pytest.fixture(name="perfcounters")
def fixture_perfcounters() -> Perfcounters:
    return Perfcounters(logging.getLogger("cmk.mkeventd.lock.perfcounters"))


@pytest.fixture(name="core_connection")
def fixture_core_connection() -> Iterator[FakeConnection]:
    core_connection = FakeConnection()
    yield core_connection
    # The EC copes with failing queries itself, so don't let a test silently rely on that.
    if core_connection.unexpected_queries:
        pytest.fail(f"unexpected Livestatus queries: {core_connection.unexpected_queries!r}")


@pytest.fixture(name="terminate_main_event")
def fixture_terminate_main_event() -> threading.Event:
    return threading.Event()


@pytest.fixture(name="reload_config_event")
def fixture_reload_config_event() -> threading.Event:
    return threading.Event()


@pytest.fixture(name="event_status")
def fixture_event_status(
    settings: ec.Settings,
    config: Config,
    perfcounters: Perfcounters,
    history: History,
    core_connection: FakeConnection,
) -> EventStatus:
    return EventStatus(
        settings,
        config,
        perfcounters,
        history,
        logging.getLogger("cmk.mkeventd.EventStatus"),
        core_connection,
    )


@pytest.fixture(name="action_runner")
def fixture_action_runner(
    request: pytest.FixtureRequest, history: History
) -> Iterator[ActionRunner]:
    """A started runner of the commands of actions, which a test stops to wait for them, recording
    them in the history fixture. Indirect parametrization limits the pending commands."""
    limit = {"max_pending": request.param} if hasattr(request, "param") else {}
    action_runner = ActionRunner(logging.getLogger("cmk.mkeventd"), history, **limit)
    action_runner.start()
    yield action_runner
    action_runner.stop(timeout=30)


@pytest.fixture(name="event_server")
def fixture_event_server(
    settings: ec.Settings,
    config: Config,
    slave_status: SlaveStatus,
    perfcounters: Perfcounters,
    lock_configuration: ECLock,
    history: History,
    event_status: EventStatus,
    core_connection: FakeConnection,
    action_runner: ActionRunner,
) -> Iterator[EventServer]:
    event_server = EventServer(
        logging.getLogger("cmk.mkeventd.EventServer"),
        settings,
        config,
        slave_status,
        perfcounters,
        lock_configuration,
        history,
        event_status,
        StatusTableEvents.columns,
        core_connection,
        SiteId("hurz"),
        action_runner,
        create_pipes_and_sockets=False,
    )
    yield event_server
    event_server.close_pipe()


@pytest.fixture(name="snmp_trap_receiving_event_server")
def fixture_snmp_trap_receiving_event_server(
    logger: logging.Logger,
    settings: ec.Settings,
    config: Config,
    slave_status: SlaveStatus,
    perfcounters: Perfcounters,
    lock_configuration: ECLock,
    history: History,
    event_status: EventStatus,
    core_connection: FakeConnection,
    action_runner: ActionRunner,
) -> Iterator[EventServer]:
    """An event server receiving SNMP traps, without opening the socket for them"""
    previous_pysnmp_logger = pysnmp.debug.logger
    event_server = EventServer(
        logger,
        settings._replace(options=settings.options._replace(snmptrap_udp=PortNumber(162))),
        config,
        slave_status,
        perfcounters,
        lock_configuration,
        history,
        event_status,
        StatusTableEvents.columns,
        core_connection,
        SiteId("hurz"),
        action_runner,
        create_pipes_and_sockets=False,
    )
    yield event_server
    # The trap parser hands its logger to PySNMP.
    pysnmp.debug.set_logger(previous_pysnmp_logger)  # type: ignore[no-untyped-call]


@pytest.fixture(name="make_status_server")
def fixture_make_status_server(
    settings: ec.Settings,
    config: Config,
    slave_status: SlaveStatus,
    perfcounters: Perfcounters,
    lock_configuration: ECLock,
    history: History,
    event_status: EventStatus,
    event_server: EventServer,
    terminate_main_event: threading.Event,
    reload_config_event: threading.Event,
    core_connection: FakeConnection,
    action_runner: ActionRunner,
) -> Iterator[MakeStatusServer]:
    """Makes the status server, see MakeStatusServer, at most once per test: It binds its socket."""
    status_servers: list[StatusServer] = []

    def make_status_server(clock: Callable[[], float]) -> StatusServer:
        status_server = StatusServer(
            logging.getLogger("cmk.mkeventd.StatusServer"),
            settings,
            config,
            slave_status,
            perfcounters,
            lock_configuration,
            history,
            event_status,
            event_server,
            terminate_main_event,
            reload_config_event,
            core_connection,
            action_runner,
            clock=clock,
            # So that a started one terminates soon
            idle_timeout=0.01,
        )
        status_servers.append(status_server)
        return status_server

    yield make_status_server
    for status_server in status_servers:
        status_server.close_unix_socket()
        status_server.close_tcp_socket()


@pytest.fixture(name="status_server")
def fixture_status_server(make_status_server: MakeStatusServer) -> StatusServer:
    return make_status_server(time.monotonic)
