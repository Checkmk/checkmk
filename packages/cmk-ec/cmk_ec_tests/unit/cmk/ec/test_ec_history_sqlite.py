#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import contextlib
import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import pytest

import cmk.ec.export as ec
from cmk.ccc.hostaddress import HostName
from cmk.ec.config import Config
from cmk.ec.history_sqlite import filters_to_sqlite_query, SQLiteHistory, SQLiteSettings
from cmk.ec.main import StatusTableEvents, StatusTableHistory
from cmk.ec.query import QueryFilter, QueryGET, StatusTable
from cmk_ec_tests.unit.helpers import (
    EVENTS_WITH_CONTACT_GROUPS,
    EVENTS_WITH_FIRST_TIMES,
    LIST_FILTER_CASES,
    TIME_FILTER_CASES,
)


def in_memory_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE history(id INTEGER, text TEXT)")
    return con


def test_equal_operator_with_matching_lower_case_argument_returns_matching_lower_case_text() -> (
    None
):
    with in_memory_db() as con:
        con.execute("INSERT INTO history VALUES(0, 'test text')")
        con.execute("INSERT INTO history VALUES(1, 'wrong text')")
        con.execute("INSERT INTO history VALUES(2, 'TEST TEXT')")
        con.execute("INSERT INTO history VALUES(3, 'TeSt tExt')")
        con.execute("INSERT INTO history VALUES(4, 'test text')")

        (query, params) = filters_to_sqlite_query(
            [
                QueryFilter(
                    column_name="event_text",
                    operator_name="=",
                    predicate=lambda _: True,
                    argument="test text",
                )
            ]
        )

        result = con.execute(query, params)
        assert result.fetchall() == [(0, "test text"), (4, "test text")]


def test_equal_operator_with_unmatching_lower_case_argument_returns_empty_result() -> None:
    with in_memory_db() as con:
        (query, params) = filters_to_sqlite_query(
            [
                QueryFilter(
                    column_name="event_text",
                    operator_name="=",
                    predicate=lambda _: True,
                    argument="test text",
                )
            ]
        )

        result = con.execute(query, params)
        assert result.fetchall() == []


Operator = Literal[">", "<", ">=", "<="]


@pytest.mark.parametrize(
    "operator, filter_value, expected_results",
    [
        (">", 3, [(4, "value4"), (5, "value5")]),
        ("<", 3, [(0, "value0"), (1, "value1"), (2, "value2")]),
        (">=", 3, [(3, "value3"), (4, "value4"), (5, "value5")]),
        ("<=", 3, [(0, "value0"), (1, "value1"), (2, "value2"), (3, "value3")]),
    ],
)
def test_case_comparative_operator_with_matching_adjacent_data_returns_matching_text(
    operator: Operator,
    filter_value: int,
    expected_results: list[tuple[int, str]],
) -> None:
    with in_memory_db() as con:
        con.execute("INSERT INTO history VALUES(0, 'value0')")
        con.execute("INSERT INTO history VALUES(1, 'value1')")
        con.execute("INSERT INTO history VALUES(2, 'value2')")
        con.execute("INSERT INTO history VALUES(3, 'value3')")
        con.execute("INSERT INTO history VALUES(4, 'value4')")
        con.execute("INSERT INTO history VALUES(5, 'value5')")

        (query, params) = filters_to_sqlite_query(
            [
                QueryFilter(
                    column_name="event_id",
                    operator_name=operator,
                    predicate=lambda _: True,
                    argument=filter_value,
                )
            ]
        )

        result = con.execute(query, params)
        assert result.fetchall() == expected_results


@pytest.mark.parametrize(
    "operator_name, argument, expected_texts",
    [
        pytest.param("=",   "disk full", {"disk full"},                  id="equal"),
        pytest.param("!=",  "disk full", {"Disk full", "CPU load high"}, id="not equal"),
        pytest.param("=~",  "DISK FULL", {"Disk full", "disk full"},     id="equal ignoring case"),
        pytest.param("!=~", "disk full", {"CPU load high"},              id="not equal ignoring case"),
        pytest.param("~",   "^disk",     {"disk full"},                  id="regex matches"),
        pytest.param("!~",  "^disk",     {"Disk full", "CPU load high"}, id="regex does not match"),
        pytest.param("~~",  "^disk",     {"Disk full", "disk full"},     id="regex matches ignoring case"),
        pytest.param("!~~", "^disk",     {"CPU load high"},              id="regex does not match ignoring case"),
    ],
)  # fmt: skip
def test_filter_operator_selects_only_the_history_entries_satisfying_it(
    history_sqlite: SQLiteHistory, operator_name: str, argument: str, expected_texts: set[str]
) -> None:
    for text in ("Disk full", "disk full", "CPU load high"):
        history_sqlite.add(event=ec.Event(text=text), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", f"Filter: event_text {operator_name} {argument}"],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == expected_texts


# Unlike COLLATE NOCASE, which folds only ASCII letters, like for the events and in Livestatus
@pytest.mark.parametrize(
    "operator_name, argument, expected_texts",
    [
        pytest.param("=~",  "äpfel",  {"Äpfel"},            id="umlaut"),
        pytest.param("=~",  "100 μs", {"100 µs"},           id="micro sign and mu"),
        pytest.param("!=~", "äpfel",  {"100 µs", "Birnen"}, id="negated"),
    ],
)  # fmt: skip
def test_equality_ignoring_case_folds_non_ascii_letters(
    history_sqlite: SQLiteHistory, operator_name: str, argument: str, expected_texts: set[str]
) -> None:
    for text in ("Äpfel", "100 µs", "Birnen"):
        history_sqlite.add(event=ec.Event(text=text), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", f"Filter: event_text {operator_name} {argument}"],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == expected_texts


@pytest.mark.parametrize(
    "operator_name",
    [
        pytest.param("=", id="equal"),
        pytest.param("=~", id="equal ignoring case"),
        pytest.param("~", id="regex matches"),
        pytest.param("~~", id="regex matches ignoring case"),
    ],
)
def test_filter_does_not_select_history_entries_without_a_value(
    history_sqlite: SQLiteHistory, operator_name: str
) -> None:
    history_sqlite.add(event=ec.Event(text="unknown", core_host=None), what="NEW")
    history_sqlite.add(event=ec.Event(text="mine", core_host=HostName("myhost")), what="NEW")
    history_sqlite.add(event=ec.Event(text="other", core_host=HostName("otherhost")), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", f"Filter: event_core_host {operator_name} myhost"],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == {"mine"}


@pytest.mark.parametrize(
    "operator_name",
    [
        pytest.param("!=", id="not equal"),
        pytest.param("!=~", id="not equal ignoring case"),
        pytest.param("!~", id="regex does not match"),
        pytest.param("!~~", id="regex does not match ignoring case"),
    ],
)
def test_negated_filter_selects_history_entries_without_a_value(
    history_sqlite: SQLiteHistory, operator_name: str
) -> None:
    history_sqlite.add(event=ec.Event(text="unknown", core_host=None), what="NEW")
    history_sqlite.add(event=ec.Event(text="mine", core_host=HostName("myhost")), what="NEW")
    history_sqlite.add(event=ec.Event(text="other", core_host=HostName("otherhost")), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", f"Filter: event_core_host {operator_name} myhost"],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == {"unknown", "other"}


@pytest.mark.parametrize("operator_name, argument, expected_texts", LIST_FILTER_CASES)
def test_list_column_filter_works_like_in_livestatus(
    history_sqlite: SQLiteHistory, operator_name: str, argument: str, expected_texts: set[str]
) -> None:
    for event in EVENTS_WITH_CONTACT_GROUPS:
        history_sqlite.add(event=event, what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        [
            "GET history",
            "Columns: event_text",
            f"Filter: event_contact_groups {operator_name} {argument}",
        ],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == expected_texts


def test_filtered_history_query_with_limit_returns_only_that_many_newest_entries(
    history_sqlite: SQLiteHistory,
) -> None:
    for text in ("one", "two", "three", "four"):
        history_sqlite.add(event=ec.Event(text=text), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", "Filter: event_text in two three four", "Limit: 2"],
        logger,
    )

    _header, *rows = table.query(query)

    assert rows == [["four"], ["three"]]


def test_in_filter_ignores_case_like_for_the_events(history_sqlite: SQLiteHistory) -> None:
    for host in ("web01", "other"):
        history_sqlite.add(event=ec.Event(text=host, host=HostName(host)), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", "Filter: event_host in WEB01"],
        logger,
    )

    _header, *rows = table.query(query)

    assert rows == [["web01"]]


def test_limit_counts_only_the_entries_the_filters_select(history_sqlite: SQLiteHistory) -> None:
    for text in ("one", "other", "newest"):
        history_sqlite.add(event=ec.Event(text=text), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        ["GET history", "Columns: event_text", "Filter: event_text in ONE", "Limit: 1"],
        logger,
    )

    _header, *rows = table.query(query)

    assert rows == [["one"]]


@pytest.mark.parametrize("operator_name, argument, expected_texts", TIME_FILTER_CASES)
def test_time_filter_compares_the_truncated_time_like_livestatus(
    history_sqlite: SQLiteHistory, operator_name: str, argument: str, expected_texts: set[str]
) -> None:
    for event in EVENTS_WITH_FIRST_TIMES:
        history_sqlite.add(event=event, what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table,
        [
            "GET history",
            "Columns: event_text",
            f"Filter: event_first {operator_name} {argument}",
        ],
        logger,
    )

    _header, *rows = table.query(query)

    assert {text for (text,) in rows} == expected_texts


def test_history_query_with_empty_in_filter_returns_no_entries(
    history_sqlite: SQLiteHistory,
) -> None:
    history_sqlite.add(event=ec.Event(text="one"), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    table = StatusTableHistory(logger, history_sqlite)
    query = QueryGET(
        lambda _name: table, ["GET history", "Columns: event_text", "Filter: event_text in"], logger
    )

    _header, *rows = table.query(query)

    assert rows == []


def test_get_with_zero_limit_does_not_fetch_the_whole_history(
    history_sqlite: SQLiteHistory,
) -> None:
    for text in ("one", "two", "three"):
        history_sqlite.add(event=ec.Event(text=text), what="NEW")
    logger = logging.getLogger("cmk.mkeventd")
    query = QueryGET(
        lambda _name: StatusTableHistory(logger, history_sqlite),
        ["GET history", "Limit: 0"],
        logger,
    )

    rows = history_sqlite.get(query)

    assert len(list(rows)) <= 1


def test_filters_to_sqlite_query_with_simple_equality_filter_has_correct_query() -> None:
    filters = [
        QueryFilter(
            column_name="event_text",
            operator_name="=",
            predicate=lambda _: True,
            argument="test_event",
        )
    ]

    assert filters_to_sqlite_query(filters) == (
        "SELECT * FROM history WHERE text = ?",
        ["test_event"],
    )


def test_in_filter_is_left_out_of_the_sqlite_query() -> None:
    """IN of SQL respects case, so the history applies the filter itself"""
    filters = [
        QueryFilter(
            column_name="event_text",
            operator_name="in",
            predicate=lambda _: True,
            argument=("test_event",),
        )
    ]

    assert filters_to_sqlite_query(filters) == ("SELECT * FROM history  ", [])


def test_filters_to_sqlite_query_with_less_than_and_greater_than_filters_have_correct_query() -> (
    None
):
    filters = [
        QueryFilter(
            column_name="event_time",
            operator_name="<",
            predicate=lambda _: True,
            argument=123456789,
        ),
        QueryFilter(
            column_name="event_time",
            operator_name=">",
            predicate=lambda _: True,
            argument=1234,
        ),
    ]
    assert filters_to_sqlite_query(filters) == (
        "SELECT * FROM history WHERE time < ? AND time > ?",
        [123456789, 1234],
    )


def test_filters_to_sqlite_query_with_regex_and_case_insensitive_equality_filters_have_correct_query() -> (
    None
):
    filters = [
        QueryFilter(
            column_name="history_who",
            operator_name="~~",
            predicate=lambda _: True,
            argument="admin",
        ),
        QueryFilter(
            column_name="event_owner",
            operator_name="=~",
            predicate=lambda _: True,
            argument="user",
        ),
    ]

    assert filters_to_sqlite_query(filters) == (
        "SELECT * FROM history WHERE regexp_nocase(?, who) AND regexp_nocase(?, owner)",
        ["admin", r"\Auser\Z"],
    )


def test_filters_to_sqlite_query_with_no_filters_gives_a_simple_select_statement() -> None:
    assert filters_to_sqlite_query([]) == ("SELECT * FROM history  ", [])


def test_filters_to_sqlite_query_raises_ValueError() -> None:
    """Wrong column name in filter raise ValueError."""

    wrong_filters = [
        QueryFilter(
            column_name="impossible_column_name",
            operator_name="=",
            predicate=lambda _: True,
            argument="test_event",
        )
    ]
    with pytest.raises(ValueError):
        filters_to_sqlite_query(wrong_filters)


def test_basic_init_history_table(history_sqlite: SQLiteHistory) -> None:
    """Basic init in memory and history table exists."""

    cur = history_sqlite.conn.cursor()
    cur.row_factory = None
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='history';")
    assert cur.fetchall()[0] == ("history",)


def test_file_add_get(history_sqlite: SQLiteHistory) -> None:
    """Add 2 documents to history, get filtered result with 1 document."""

    event1 = ec.Event(
        host=HostName("ABC1"),
        text="Event1 text",
        core_host=HostName("ABC"),
        id=1,
        count=1,
        first=1.1,
        last=1.111,
        priority=100,
        host_in_downtime=False,
        contact_groups=("some string1", "another string1"),
    )
    event2 = ec.Event(
        host=HostName("ABC2"),
        text="Event2 text",
        core_host=HostName("ABC"),
        id=2,
        count=2,
        first=2.0,
        last=2.222,
        priority=200,
        host_in_downtime=True,
        contact_groups=("some string2", "another string2"),
    )

    history_sqlite.add(event=event1, what="NEW")
    history_sqlite.add(event=event2, what="NEW")

    logger = logging.getLogger("cmk.mkeventd")

    def get_table(name: str) -> StatusTable:
        assert name == "history"
        return StatusTableHistory(logger, history_sqlite)

    query = QueryGET(
        get_table,
        ["GET history", "Columns: history_what event_host", "Filter: event_host = ABC1"],
        logger,
    )

    query_result = history_sqlite.get(query)

    (row,) = query_result

    # check for several possible types: int, float, str, bool, list/tuple
    assert row["what"] == "NEW"  # type: ignore[call-overload]
    assert row["host"] == "ABC1"  # type: ignore[call-overload]
    assert row["id"] == 1  # type: ignore[call-overload]
    assert row["count"] == 1  # type: ignore[call-overload]
    assert row["first"] == 1.1  # type: ignore[call-overload]
    assert row["last"] == 1.111  # type: ignore[call-overload]
    assert row["priority"] == 100  # type: ignore[call-overload]
    assert row["host_in_downtime"] is False  # type: ignore[call-overload]
    assert row["contact_groups"] == ["some string1", "another string1"]  # type: ignore[call-overload]


def test_housekeeping(history_sqlite: SQLiteHistory) -> None:
    """Add 2 events to history, drop the older one."""

    event1 = ec.Event(host=HostName("ABC1"), text="Event1 text", core_host=HostName("ABC"))
    event2 = ec.Event(host=HostName("ABC2"), text="Event2 text", core_host=HostName("ABC"))
    history_sqlite.add(event=event1, what="NEW")
    history_sqlite.add(event=event2, what="NEW")

    with history_sqlite.conn as connection:
        cur = connection.cursor()
        cur.execute("SELECT count(*) FROM history;")
        assert cur.fetchone()["count(*)"] == 2

        cur.execute("UPDATE history set time = 123456 where host = 'ABC1'")
        history_sqlite.housekeeping()
        cur.execute("SELECT count(*) FROM history;")
        assert cur.fetchone()["count(*)"] == 1


class _WatchedLock:
    """A lock which tells via the event when a thread has to wait for it"""

    def __init__(self, waiting: threading.Event) -> None:
        self._lock = threading.Lock()
        self._waiting = waiting

    def __enter__(self) -> None:
        if not self._lock.acquire(blocking=False):
            self._waiting.set()
            self._lock.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self._lock.release()


def test_housekeeping_during_a_query_vacuums_the_database(
    settings: ec.Settings, config: Config, tmp_path: Path
) -> None:
    # Set once the housekeeping waits for the query or is done, e.g. failed
    waiting_or_done = threading.Event()
    history = SQLiteHistory(
        SQLiteSettings.from_settings(settings, database=tmp_path / "history.sqlite"),
        # The housekeeping deletes all entries and always vacuums.
        config | {"archive_mode": "sqlite", "history_lifetime": 0, "sqlite_freelist_size": 0},
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
        lock=_WatchedLock(waiting_or_done),
    )
    for _ in range(100):  # pages for the housekeeping to free
        history.add(event=ec.Event(text="x" * 1000), what="NEW")
    errors: list[Exception] = []

    def housekeeping() -> None:
        try:
            history.housekeeping()
        except Exception as e:
            errors.append(e)
        finally:
            waiting_or_done.set()

    housekeeper = threading.Thread(target=housekeeping)

    def start_housekeeping_at_the_first_entry(_text: object) -> bool:
        if housekeeper.ident is None:
            housekeeper.start()
            assert waiting_or_done.wait(timeout=30), "housekeeping neither waited nor finished"
        return True

    logger = logging.getLogger("cmk.mkeventd")
    query = QueryGET(lambda _name: StatusTableHistory(logger, history), ["GET history"], logger)
    # A filter selecting all entries, which starts the housekeeping while the query reads them
    query.filters.append(QueryFilter("event_text", "!=", start_housekeeping_at_the_first_entry, ""))

    history.get(query)
    housekeeper.join()
    free_pages = history.conn.execute("PRAGMA freelist_count").fetchone()[0]
    history.close()

    assert (errors, free_pages) == ([], 0)


def _add_entry(history: SQLiteHistory) -> None:
    history.add(event=ec.Event(text="disk full"), what="NEW")


def _flush(history: SQLiteHistory) -> None:
    history.flush()


@pytest.mark.parametrize(
    ("statement", "write"),
    [
        pytest.param("INSERT", _add_entry, id="adding an entry"),
        pytest.param("DELETE", _flush, id="flushing"),
    ],
)
def test_housekeeping_while_writing_vacuums_the_database(
    settings: ec.Settings,
    config: Config,
    tmp_path: Path,
    statement: Literal["INSERT", "DELETE"],
    write: Callable[[SQLiteHistory], None],
) -> None:
    # Set once the housekeeping waits for the writing or is done, e.g. failed
    waiting_or_done = threading.Event()
    history = SQLiteHistory(
        SQLiteSettings.from_settings(settings, database=tmp_path / "history.sqlite"),
        # The housekeeping deletes all entries and always vacuums.
        config | {"archive_mode": "sqlite", "history_lifetime": 0, "sqlite_freelist_size": 0},
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
        lock=_WatchedLock(waiting_or_done),
    )
    for _ in range(100):  # pages for the housekeeping to free
        history.add(event=ec.Event(text="x" * 1000), what="NEW")
    errors: list[Exception] = []

    def housekeeping() -> None:
        try:
            history.housekeeping()
        except Exception as e:
            errors.append(e)
        finally:
            waiting_or_done.set()

    # A daemon thread doesn't keep pytest from exiting if it stays blocked.
    housekeeper = threading.Thread(target=housekeeping, daemon=True)
    # Recorded instead of asserted right away: SQLite would replace the AssertionError by its own.
    waited_or_done: list[bool] = []

    def start_housekeeping() -> None:
        if housekeeper.ident is not None:  # e.g. for each further entry flushing deletes
            return
        housekeeper.start()
        waited_or_done.append(waiting_or_done.wait(timeout=30))

    # Starts the housekeeping while writing, within the transaction of the writing
    history.conn.create_function("start_housekeeping", 0, start_housekeeping)
    history.conn.execute(
        f"CREATE TEMP TRIGGER start_housekeeping AFTER {statement} ON history "
        "BEGIN SELECT start_housekeeping(); END;"
    )

    try:
        write(history)
        housekeeper.join(timeout=30)
        free_pages = history.conn.execute("PRAGMA freelist_count").fetchone()[0]
    finally:
        history.close()

    assert (waited_or_done, errors, free_pages) == ([True], [], 0)


def test_closing_while_an_entry_is_added_waits_for_it(
    settings: ec.Settings, config: Config, tmp_path: Path
) -> None:
    database = tmp_path / "history.sqlite"
    # Set once closing waits for the entry or is done, e.g. failed
    waiting_or_done = threading.Event()
    history = SQLiteHistory(
        SQLiteSettings.from_settings(settings, database=database),
        config | {"archive_mode": "sqlite"},
        logging.getLogger("cmk.mkeventd"),
        StatusTableEvents.columns,
        StatusTableHistory.columns,
        lock=_WatchedLock(waiting_or_done),
    )
    errors: list[Exception] = []

    def close() -> None:
        try:
            history.close()
        except Exception as e:
            errors.append(e)
        finally:
            waiting_or_done.set()

    # A daemon thread doesn't keep pytest from exiting if it stays blocked.
    closer = threading.Thread(target=close, daemon=True)
    # Recorded instead of asserted right away: SQLite would replace the AssertionError by its own.
    waited_or_done: list[bool] = []

    def start_closing() -> None:
        closer.start()
        waited_or_done.append(waiting_or_done.wait(timeout=30))

    # Starts closing while the entry is added, within its transaction
    history.conn.create_function("start_closing", 0, start_closing)
    history.conn.execute(
        "CREATE TEMP TRIGGER start_closing AFTER INSERT ON history "
        "BEGIN SELECT start_closing(); END;"
    )

    try:
        history.add(event=ec.Event(text="disk full"), what="NEW")
    except Exception as e:
        errors.append(e)
    closer.join(timeout=30)
    with contextlib.closing(sqlite3.connect(database)) as connection:
        entries = connection.execute("SELECT COUNT(*) FROM history").fetchone()[0]

    assert (waited_or_done, errors, entries) == ([True], [], 1)
