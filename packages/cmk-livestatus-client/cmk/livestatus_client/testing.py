#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

"""This module collects code which helps with testing Checkmk.

For code to be admitted to this module, it should itself be tested thoroughly, so we won't
have any friction during testing with these helpers themselves.

"""

import collections
import datetime as dt
import io
import itertools
import json
import operator
import re
import socket
import statistics
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Literal, override
from unittest import mock

from cmk.ccc.site import SiteId

from ._connection import (
    LivestatusTestingError,
    MultiSiteConnection,
    SiteConfiguration,
    SiteConfigurations,
)

# TODO: Make livestatus.py a well tested package on pypi
# TODO: Move this code to the livestatus package

MatchType = Literal["strict", "ellipsis", "loose"]
Operator = str
OperatorFunc = Callable[[Any, Any], bool]
Response = list[list[Any]]
ResultEntry = dict[str, Any]
ResultList = list[ResultEntry]
FilterKeyFunc = Callable[[ResultEntry], bool]
ReduceFunc = Callable[[list[Any]], Any]
# TODO: Integrate NewType into the internal interfaces.
SiteName = str  # NewType("SiteName", str)
ColumnName = str  # NewType("ColumnName", str)
TableName = str  # NewType("TableName", str)
Tables = dict[TableName, dict[SiteName, ResultList]]


class FakeSocket:
    def __init__(self, mock_live: MockSingleSiteConnection) -> None:
        self.mock_live = mock_live
        (self._write_socket, self._read_socket) = socket.socketpair()
        # The fake socket always states that there is something to read
        # (otherwise, select/poll calls on this fake socket will run into a timeout)
        # The actual (fake) data is not send/received via this FakeSocket fds, anyway
        self._write_socket.send(b"This could be your data")

    def settimeout(self, timeout: int | None) -> None:
        pass

    def connect(self, address: str) -> None:
        pass

    def fileno(self) -> int:
        return self._read_socket.fileno()

    def close(self) -> None:
        return

    def recv(self, length: int) -> bytes:
        return self.mock_live.socket_recv(length)

    def send(self, data: bytes) -> None:
        return self.mock_live.socket_send(data)

    def sendall(self, data: bytes) -> None:
        return self.mock_live.socket_send(data)


def _make_livestatus_response(response: Response, output_format: str) -> str:
    """Build a (almost) convincing LiveStatus response

    Special response headers (except OutputFormat) are not honored yet.

    >>> resp = [['foo', b"bar"], [1, {}]]

    >>> _make_livestatus_response(resp, "json")
    '200          25\\n[["foo", "bar"], [1, {}]]'

    >>> _make_livestatus_response(resp, "python3")
    "200          26\\n[['foo', b'bar'], [1, {}]]"

    >>> _make_livestatus_response(resp, "json")[:16]
    '200          25\\n'

    Args:
        response:
            Some python struct.

    Returns:
        The fake LiveStatus response as a string.

    """
    if output_format == "json":
        # NOTE:
        #   need to ensure bytes are also strings, because json.dumps will throw an ValueError
        #   otherwise. I assume they are encoded as utf-8.
        response = [
            [x.decode("utf-8") if isinstance(x, bytes) else x for x in row] for row in response
        ]
        data = json.dumps(response)
    elif output_format == "python3":
        data = repr(response)
    else:
        raise ValueError(f"Unknown output format: {output_format}")

    return _response_with_header(200, data)


def _response_with_header(code: int, data: str) -> str:
    """The data with the 16-byte header of `ResponseHeader: fixed16` in front of it.

    >>> _response_with_header(200, "[]")
    '200           2\\n[]'
    """
    return f"{code:<3} {len(data):>11}\n{data}"


class _ErrorAnswer(Exception):
    """The site answers the query with a status other than 200, like the core does."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class MockLiveStatusConnection:
    """Mock a LiveStatus connection.

    NOTE:
        You probably want to use the fixture: cmk.gui.conftest:mock_livestatus

    This object can remember queries and the order in which they should arrive. Once the expected
    query was accepted the query is evaluated and a response is constructed from stored table data.

    It is up to the test-writer to set the appropriate queries and populate the table data.

    The class will verify that the expected queries (and _only_ those) are being issued
    in the `with` block. This means that:
         * Any additional query will trigger a LivestatusTestingError
         * Any missing query will trigger a LivestatusTestingError
         * Any mismatched query will trigger a LivestatusTestingError
         * Any wrong order of queries will trigger a LivestatusTestingError

    Examples:

        This test will pass:

            >>> live = MockLiveStatusConnection()
            >>> _ = live.expect_query("GET hosts\\nColumns: name")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query("GET hosts\\nColumns: name")[0]
            [['heute'], ['example.com']]

            >>> _ = live.expect_query("GET services\\nColumns: description\\nColumnHeaders: on")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query(
            ...         "GET services\\nColumns: description\\nColumnHeaders: on")[0]
            [['description'], ['Memory'], ['CPU load'], ['CPU load']]

        This test will pass as well (useful in real GUI or REST-API calls):

            >>> live = MockLiveStatusConnection()
            >>> with live:
            ...     response = live.result_of_next_query(
            ...         'GET status\\n'
            ...         'Columns: livestatus_version program_version program_start '
            ...         'num_hosts num_services max_long_output_size core_pid edition'
            ...     )[0]
            ...     # Response looks like [['2020-07-03', 'Check_MK 2020-07-03', 1593762478, 1, 2, 2000, 36, 'raw']]
            ...     assert len(response) == 1
            ...     assert len(response[0]) == 8

        Some Stats calls are supported as well:

            >>> live = MockLiveStatusConnection()
            >>> _ = live.expect_query("GET hosts\\nColumns: filename\\nStats: state > 0")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query(
            ...         'GET hosts\\n'
            ...         'Cache: reload\\n'
            ...         'Columns: filename\\n'
            ...         'Stats: state > 0'
            ...     )[0]
            [['/wato/hosts.mk', 1]]

        A row query returns at most the rows that Limit allows:

            >>> live = MockLiveStatusConnection()
            >>> _ = live.expect_query("GET hosts\\nColumns: name\\nLimit: 1")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query("GET hosts\\nColumns: name\\nLimit: 1")[0]
            [['heute']]

        A sorted query keeps all rows, because the mock does not sort:

            >>> live = MockLiveStatusConnection()
            >>> _ = live.expect_query("GET hosts\\nColumns: name\\nOrderBy: name\\nLimit: 1")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query(
            ...         "GET hosts\\nColumns: name\\nOrderBy: name\\nLimit: 1"
            ...     )[0]
            [['heute'], ['example.com']]

        This example will fail due to missing queries:

            >>> live = MockLiveStatusConnection()
            >>> with live():  # works either when called or not called
            ...      pass
            Traceback (most recent call last):
            ...
            cmk.livestatus_client._connection.LivestatusTestingError: Expected queries were not queried on site 'NO_SITE':
             * 'GET status\\nColumns: livestatus_version program_version \
program_start num_hosts num_services max_long_output_size core_pid edition'
            <BLANKLINE>
            No queries were sent to site NO_SITE.


        This example will fail due to a wrong query being issued:

            >>> live = MockLiveStatusConnection().expect_query("Hello world!")
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query("Foo bar!")
            Traceback (most recent call last):
            ...
            cmk.livestatus_client._connection.LivestatusTestingError: Expected query (strict) on site 'NO_SITE':
             * 'Hello world!'
            Got query:
             * 'Foo bar!'
            <BLANKLINE>
            The following queries were sent to site NO_SITE:
             * 'Foo bar!'


        This example will fail due to a superfluous query being issued:

            >>> live = MockLiveStatusConnection()
            >>> with live(expect_status_query=False):
            ...     live.result_of_next_query("Spanish inquisition!")
            Traceback (most recent call last):
            ...
            cmk.livestatus_client._connection.LivestatusTestingError: Got unexpected query on site 'NO_SITE':
             * 'Spanish inquisition!'
            <BLANKLINE>
            The following queries were sent to site NO_SITE:
             * 'Spanish inquisition!'


        Using the new site parameter, we can add data to specific sites.

            >>> conn = MockLiveStatusConnection()
            >>> _ = conn.expect_query("GET hosts")

            >>> len(conn.result_of_next_query("GET hosts")[0])
            2

            >>> _ = conn.expect_query("GET hosts\\nColumns: name\\nColumnHeaders: on")
            >>> conn.result_of_next_query("GET hosts\\nColumns: name\\nColumnHeaders: on")[0]
            [['name'], ['heute'], ['example.com']]

            >>> conn.add_table('hosts', [{'name': 'morgen'}], site='remote')

            >>> _ = conn.expect_query("GET hosts\\nColumns: name\\nColumnHeaders: on")
            >>> conn.result_of_next_query("GET hosts\\nColumns: name\\nColumnHeaders: on")[0]
            [['name'], ['heute'], ['example.com'], ['morgen']]

    """

    def __init__(self) -> None:
        self.sites: list[SiteName] = []
        self._connections: dict[SiteName, MockSingleSiteConnection] = collections.OrderedDict()
        self._expect_status_query: bool | None = None
        self.tables: Tables = {}
        self._disabled: set[SiteName] = set()
        self.set_sites(["NO_SITE", "remote", "local"])

    def set_sites(self, site_names: list[ColumnName]) -> None:
        """Set a new list of sites to be queried.

        NOTE: This resets all table data to the default data.

        Args:
            site_names:
                A list of site names.

        """
        self.sites = site_names
        self.tables.clear()
        for table_name, table in _default_tables().items():
            self.add_table(table_name, table)

    @property
    def connections(self) -> Mapping[SiteName, MockSingleSiteConnection]:
        for site_name in self.sites:
            if site_name not in self._connections:
                self._connections[site_name] = MockSingleSiteConnection(site_name, self)
        return self._connections

    def disable_site(self, site: SiteName) -> MockLiveStatusConnection:
        """Switch the site off, like a user does in the GUI, so the GUI does not connect to it.

        The site gets no query, so it expects none. Switch the site off before you set the
        expected queries.

        Examples:

            >>> live = MockLiveStatusConnection().disable_site("remote")
            >>> live.enabled_and_disabled_sites(None)[1]
            {'remote': {'socket': 'unix:'}}
        """
        self.make_site_unreachable(site)
        self._disabled.add(site)
        return self

    def create_socket(self, family: object, site_name: SiteName | None) -> FakeSocket:  # noqa: ARG002
        if site_name is None:  # plain SingleConnection instantiated by hand
            site_name = self.sites[0]
        return self.connections[site_name].socket

    def result_of_next_query(self, query: str) -> tuple[Response, str]:
        result = []
        single_conn: MockSingleSiteConnection
        show_columns = _show_columns(query)
        output_format = pick_header(query, "OutputFormat", "json")
        for conn_number, single_conn in enumerate(
            (conn for conn in self.connections.values() if not conn.unreachable), start=0
        ):
            for row_number, row in enumerate(single_conn.result_of_next_query(query)[0], start=0):
                # We only want to see the column descriptions once. For all the other sites,
                # we skip these.
                if show_columns and conn_number > 0 and row_number == 0:
                    continue

                # We skip empty lists which signal "nothing found" from a site.
                if not row:
                    continue

                result.append(row)

        return result, output_format

    def enabled_and_disabled_sites(self, user_id: object) -> tuple[dict, dict]:  # noqa: ARG002
        """This method is used to inject the currently configured sites into livestatus.py"""
        sites = {site_name: {"socket": "unix:"} for site_name in self.sites}
        return (
            {site: spec for site, spec in sites.items() if site not in self._disabled},
            {site: spec for site, spec in sites.items() if site in self._disabled},
        )

    def __call__(self, expect_status_query: bool = True) -> MockLiveStatusConnection:
        self._expect_status_query = expect_status_query
        return self

    def __enter__(self) -> MockLiveStatusConnection:
        # This simulates a call to sites.live(). Upon call of sites.live(), the connection will be
        # ensured via _ensure_connected. This sends off a specific query to LiveStatus which we
        # expect to be called as the first query.
        if self._expect_status_query is None:
            self._expect_status_query = True

        if self._expect_status_query:
            # cmk.gui.sites._connect_multiple_sites asks for some specifics upon initial connection.
            # We expect this query and give the expected result.
            query = [
                "GET status",
                "Columns: livestatus_version program_version program_start num_hosts num_services max_long_output_size core_pid edition",
            ]
            self.expect_query(query, force_pos=0)  # first query to be expected

        for single_conn in self.connections.values():
            single_conn.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type:
            raise
        for single_conn in self.connections.values():
            single_conn.__exit__(exc_type, exc_val, exc_tb)

    def add_table(
        self,
        table_name: TableName,
        table_data: ResultList,
        site: SiteName | None = None,
    ) -> None:
        """Add the data of a table.

        This is desirable in tests, to isolate the individual tests from one another. It is not
        recommended using the global test-data for all the tests.

        Args:
            table_name:
                The name of the Livestatus table.

            table_data:
                A list of dicts where each dict represents a row of the table. The keys of the
                dicts represent the columns of the Livestatus table.

            site:
                Optionally a site where the table should be added. NOTE: When this is not given,
                it defaults to the FIRST SITE configured.

        Examples:

            If a table is set, the table is replaced.

                >>> host_list = [{'name': 'heute'}, {'name': 'gestern'}]
                >>> live = MockLiveStatusConnection()
                >>> live.set_sites(['local'])

                >>> _ = live.add_table('hosts', host_list)

            The table actually gets replaced, but only for this instance.

                >>> live.tables['hosts']['local'] == host_list
                True

                >>> live = MockLiveStatusConnection()
                >>> live.tables['hosts']['local'] == host_list
                False
        """
        if site and site not in self.sites:
            raise ValueError(f"Unknown site: {site!r}")
        if site is None:
            site = self.sites[0]
        self.tables.setdefault(table_name, {})
        for _site in self.sites:
            self.tables[table_name].setdefault(_site, [])
        self.tables[table_name][site] = table_data

    def expect_query(
        self,
        query: str | list[str],
        match_type: MatchType = "strict",
        force_pos: int | None = None,
        sites: Collection[SiteName] | None = None,
        error: tuple[int, str] | None = None,
    ) -> MockLiveStatusConnection:
        """Add a LiveStatus query to be expected by this class.

        This method is chainable, as it returns the instance again.

        Args:
            query:
                The expected query. Maybe a `str` or a list of `str` which, in the list case, will
                be joined by newlines.

            match_type:
                Flags with which to decide comparison behavior.
                Can be either 'strict' or 'ellipsis'. In case of 'ellipsis', the supplied query
                can have placeholders in the form of '...'. These placeholders are ignored in the
                comparison.

            force_pos:
                Only used internally. Ignore.

            sites:
                Optionally the sites where the query should be expected. NOTE: When this is not
                given, we default to all configured sites, unless the query stats with `COMMAND`. In
                this case, we default to the FIRST SITE configured.

            error:
                Optionally a status and a message. The site then answers the query with them,
                like the core answers a query that it cannot run, instead of with rows.

        Returns:
            The object itself, so you can chain.

        Raises:
            ValueError: when an unknown `match_type` is given, or the query would be expected on
                an unknown or unreachable site: one named in `sites`, or the first site for a
                `COMMAND`.
        """
        if isinstance(query, list):
            query = "\n".join(query)
        query = query.rstrip()

        if sites is None and query.startswith("COMMAND"):
            sites = self.sites[:1]

        if sites is not None:
            if unknown_sites := set(sites) - set(self.connections):
                raise ValueError(f"Unknown site(s): {','.join(unknown_sites)}")
            if dead_sites := [site for site in sites if self.connections[site].unreachable]:
                raise ValueError(f"Unreachable site(s) get no query: {','.join(dead_sites)}")
            connections: Iterable[MockSingleSiteConnection] = (
                self.connections[site] for site in sites
            )
        else:
            connections = (conn for conn in self.connections.values() if not conn.unreachable)

        for single_conn in connections:
            single_conn.expect_query(query, match_type, force_pos, error)
        return self

    def make_site_unreachable(self, site_name: SiteName) -> MockLiveStatusConnection:
        """Let every query to the site fail, as with a remote site that went down.

        The multi-site connection then lists the site among its dead sites. Call it before
        expecting queries: those for every site leave it out from then on, those aimed at it are
        rejected.

        Raises:
            ValueError: when the site is unknown or queries are already expected on it.
        """
        if site_name not in self.sites:
            raise ValueError(f"Unknown site: {site_name!r}")
        self.connections[site_name].make_unreachable()
        return self


def execute_query(
    tables: Tables,
    query: str,
    site_name: SiteName,
) -> tuple[Response, list[ColumnName]]:
    """Execute a Livestatus query against a dict of table data.

    This function will evaluate the query and gather the correct information
    from the tables it knows. It will then construct a list of lists Livestatus
    response.

    Args:
        tables:
            A dict where the key is the table name and the value is a list of dicts
            where each dict is a row of the column.

        query:
            A Livestatus query as a string.

        site_name:
            The site_name to pick the correct table data and construct better error messages.

    Returns:
        A list of lists
    """
    table = _table_of_query(query)
    # If the columns are explicitly asked for, we get the columns here.
    query_columns = _column_of_query(query) or []

    reducers = _stats_reducers(query)
    columns: list[ColumnName] = list(query_columns)
    if reducers:
        columns += [f"stats_{count}" for count in range(1, len(reducers) + 1)]
    elif table and not query_columns:
        # Otherwise, we figure out the columns from the table store.
        for entry in tables[table].get(site_name, []):
            columns = sorted(entry.keys())
            break

    # If neither table nor columns can't be deduced, we default to an empty response.
    result = []
    if table and columns:
        # We check the store for data and filter for the actual data that is requested.
        if table not in tables:
            raise LivestatusTestingError(
                f"Table {table!r} not stored on site {site_name!r}. Call .add_table(...)"
            )

        # Filtering and Aggregating
        filtered_dicts = evaluate_filter(query, tables[table].get(site_name, []))
        # The mock neither sorts nor cuts the input of Stats, so these queries keep all rows.
        if (
            not reducers
            and not pick_header(query, "OrderBy", "")
            and (limit := pick_header(query, "Limit", ""))
        ):
            filtered_dicts = filtered_dicts[: int(limit)]
        result_dicts = _aggregate(reducers, query_columns, filtered_dicts)
        row_columns = query_columns if reducers else columns

        # Flatten the result for serialization.
        for entry in result_dicts:
            row = []
            for col in row_columns:
                try:
                    row.append(entry[col])
                except KeyError as exc:
                    raise KeyError(
                        f"Column '{col}' not in result. Add to test-data or fix query."
                    ) from exc

            for col in sorted(
                (key for key in entry if key.startswith("stat_")), key=lambda key: int(key[5:])
            ):
                row.append(entry[col])
            result.append(row)

    return result, columns


def pick_header(query: str, header_name: str, default: str | None = None) -> str:
    """Pick a header from a query.

    Examples:

        >>> pick_header("GET hosts", "OutputFormat", default="json")
        'json'

        >>> pick_header("GET hosts\\nOutputFormat: python", "OutputFormat")
        'python'

        >>> pick_header("GET hosts", "OutputFormat")
        Traceback (most recent call last):
        ...
        ValueError: Header OutputFormat not found in query.

    Args:
        query:
            A Livestatus query as a string.

        header_name:
            The name of the header to pick.

        default:
            The default value to return if the header is not found.

    Returns:
        The header value.
    """
    for line in query.split("\n"):
        if line.startswith(header_name):
            return line.split(": ", 1)[1]

    if default is not None:
        return default

    raise ValueError(f"Header {header_name} not found in query.")


def remove_headers(query: str, headers: list[str]) -> str:
    """Remove specific Livestatus headers from a query

    Examples:

        >>> remove_headers("GET hosts\\nCache: reload\\nKeepalive: on", ['Cache', 'Keepalive'])
        'GET hosts'

    Args:
        query:
            The Livestatus query as a string

        headers:
            A list of Livestatus header names which shall be removed from this query.

    Returns:
        The query with the headers removed.

    """
    result = []
    for line in query.split("\n"):
        header = line.split(": ", 1)[0]
        if header in headers:
            continue
        result.append(line)
    return "\n".join(result)


class MockSingleSiteConnection:
    def __init__(self, site_name: SiteName, multisite_connection: MockLiveStatusConnection) -> None:
        self._sent_queries: list[bytes] = []
        self._site_name = site_name
        self._multisite = multisite_connection
        self._last_response: io.StringIO | None = None
        self._expected_queries: list[tuple[str, MatchType, tuple[int, str] | None]] = []
        self.unreachable = False

        self.socket = FakeSocket(self)

    def make_unreachable(self) -> None:
        if self._expected_queries:
            raise ValueError(
                f"Queries are already expected on site {self._site_name!r}, "
                "so it cannot become unreachable"
            )
        self.unreachable = True

    def _format_sent_queries(self) -> str:
        if not self._sent_queries:
            return f"\n\nNo queries were sent to site {self._site_name}."
        formatted_queries = "\n".join(["* " + repr(query.decode()) for query in self._sent_queries])
        return (
            f"\n\nThe following queries were sent to site {self._site_name}:\n {formatted_queries}"
        )

    @override
    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} id={id(self)} site={self._site_name}>"

    def expect_query(
        self,
        query: str | list[str],
        match_type: MatchType = "strict",
        force_pos: int | None = None,
        error: tuple[int, str] | None = None,
    ) -> MockSingleSiteConnection:
        if match_type not in ("strict", "ellipsis", "loose"):
            raise ValueError(f"match_type {match_type!r} not supported.")

        if isinstance(query, list):
            query = "\n".join(query)

        if force_pos is not None:
            self._expected_queries.insert(force_pos, (query, match_type, error))
        else:
            self._expected_queries.append((query, match_type, error))
        return self

    def result_of_next_query(self, query: str) -> tuple[Response, str]:
        self._sent_queries.append(query.encode())
        if not self._expected_queries:
            raise LivestatusTestingError(
                f"Got unexpected query on site {self._site_name!r}:"
                "\n"
                f" * {repr(query)}"
                f"{self._format_sent_queries()}"
            )

        expected_query, match_type, error = self._expected_queries.pop(0)
        output_format = pick_header(query, "OutputFormat", "json")

        if query.startswith("GET "):
            # FIXME: Needs to be a bit more strict. We remove them on both sides to make the
            #        queries comparable.
            headers_to_remove = [
                "Cache",
                "Localtime",
                "OutputFormat",
                "KeepAlive",
                "ResponseHeader",
            ]
            expected_query = remove_headers(expected_query, headers_to_remove)
            query = remove_headers(query, headers_to_remove)

        if not _compare(expected_query, query, match_type):
            raise LivestatusTestingError(
                f"Expected query ({match_type}) on site {self._site_name!r}:\n"
                f" * {repr(expected_query)}\n"
                f"Got query:\n"
                f" * {repr(query)}"
                f"{self._format_sent_queries()}"
            )

        if error is not None:
            raise _ErrorAnswer(*error)

        def _generate_output() -> Iterable[list[ColumnName]]:
            if query.startswith("COMMAND"):
                return
            _response, _columns = execute_query(self._multisite.tables, query, self._site_name)

            if _show_columns(query):
                yield _columns

            yield from _response

        return list(_generate_output()), output_format

    def socket_recv(self, length: int) -> bytes:
        if self._last_response is None:
            raise LivestatusTestingError("Nothing sent yet. Can't receive!")
        return self._last_response.read(length).encode("utf-8")

    def socket_send(self, data: bytes) -> None:
        if self.unreachable:
            raise ConnectionRefusedError(f"Site {self._site_name!r} does not answer")
        self._sent_queries.append(data)
        if data[-2:] == b"\n\n":
            data = data[:-2]
        try:
            response, output_format = self.result_of_next_query(data.decode("utf-8"))
        except _ErrorAnswer as answer:
            # The core ends each error message with a line break (OutputBuffer::setError).
            error = _response_with_header(answer.code, f"{answer.message}\n")
            self._last_response = io.StringIO(error)
            return
        self._last_response = io.StringIO(_make_livestatus_response(response, output_format))

    def __enter__(self) -> None:
        pass

    def __exit__(self, *exc_info: object) -> None:
        if self._expected_queries:
            remaining_queries = ""
            for query in self._expected_queries:
                remaining_queries += f"\n * {repr(query[0])}"
            raise LivestatusTestingError(
                f"Expected queries were not queried on site {self._site_name!r}:{remaining_queries}"
                f"{self._format_sent_queries()}"
            )


def _show_columns(query: str) -> bool:
    header_dict = _unpack_headers(query)
    return header_dict.pop("ColumnHeaders", "off") == "on"


def _default_tables() -> dict[TableName, ResultList]:
    # Just that parse_check_mk_version is happy we replace the dashes with dots.
    _today = str(dt.datetime.now(tz=dt.UTC).date()).replace("-", ".")
    _program_start_timestamp = int(time.time())
    return {
        "status": [
            {
                "livestatus_version": _today,
                "program_version": f"Check_MK {_today}",
                "program_start": _program_start_timestamp,
                "max_long_output_size": 2000,
                "num_hosts": 1,
                "num_services": 36,
                "helper_usage_fetcher": 0.00151953,
                "helper_usage_checker": 0.00151953,
                "helper_usage_generic": 0.00151953,
                "average_latency_checker": 0.0846039,
                "average_latency_fetcher": 0.0846039,
                "average_latency_generic": 0.0846039,
                "core_pid": 12345,
                "edition": "raw",
            }
        ],
        "downtimes": [
            {
                "id": 54,
                "host_name": "heute",
                "service_description": "CPU load",
                "is_service": 1,
                "author": "cmkadmin",
                "start_time": 1593770319,
                "end_time": 1596448719,
                "recurring": 0,
                "comment": "Downtime for service",
                "fixed": 1,
                "duration": 0,
            }
        ],
        "hosts": [
            {
                "name": "heute",
                "parents": ["example.com"],
                "filename": "/wato/hosts.mk",
                "state": 1,
            },
            {
                "name": "example.com",
                "parents": [],
                "filename": "/wato/hosts.mk",
                "state": 0,
            },
        ],
        "services": [
            {
                "host_name": "example.com",
                "description": "Memory",
            },
            {
                "host_name": "example.com",
                "description": "CPU load",
            },
            {
                "host_name": "heute",
                "description": "CPU load",
            },
        ],
        "hostgroups": [
            {
                "name": "heute",
                "members": ["heute"],
            },
            {
                "name": "example",
                "members": ["example.com", "heute"],
            },
        ],
        "servicegroups": [
            {
                "name": "heute",
                "members": [["heute", "Memory"]],
            },
            {
                "name": "example",
                "members": [
                    ["example.com", "Memory"],
                    ["example.com", "CPU load"],
                    ["heute", "CPU load"],
                ],
            },
        ],
    }


def _compare(expected: str, query: str, match_type: MatchType) -> bool:
    """Compare two strings on different ways.

    Examples:

        >>> _compare("asdf", "asdf", "strict")
        True

        >>> _compare("...", "asdf", "ellipsis")
        True

        >>> _compare("...b", "abc", "ellipsis")
        False

        >>> _compare("foo", "asdf", "ellipsis")
        False

        >>> _compare("Hello ... world!", "Hello cruel world!", "ellipsis")
        True

        >>> _compare("COMMAND [...] DEL_FOO;", "COMMAND [123] DEL_FOO;", "ellipsis")
        True

        >>> _compare("GET hosts\\nColumns: name",
        ...          "GET hosts\\nCache: reload\\nColumns: name\\nLocaltime: 12345",
        ...          'loose')
        True

        >>> _compare("GET hosts\\nColumns: name",
        ...          "GET hosts\\nCache: reload\\nColumns: alias name\\nLocaltime: 12345",
        ...          'loose')
        False

    Args:
        expected:
            The expected string.
            When `match_type` is set to 'ellipsis', may contain '...' for placeholders.

        query:
            The string to compare the pattern with.

        match_type:
            Strict comparisons or with placeholders.

    Returns:
        A boolean, indicating the match.

    """
    if match_type == "loose":
        # FIXME: Too loose, needs to be more strict.
        #   "GET hosts" also matches "GET hosts\nColumns: ..." which should not be possible.
        string_lines = query.split("\n")
        for line in expected.split("\n"):
            if line not in string_lines:
                result = False
                break
        else:
            result = True
    elif match_type == "strict":
        result = expected == query
    elif match_type == "ellipsis":
        final_pattern = (
            expected.replace("[", "\\[").replace("+", "\\+").replace("...", ".*?")
        )  # non-greedy match
        result = bool(re.match(f"^{final_pattern}$", query))
    else:
        raise LivestatusTestingError(f"Unsupported match behaviour: {match_type}")

    return result


def evaluate_stats(query: str, columns: list[ColumnName], result: ResultList) -> ResultList:
    """Aggregate the result set, as told by the Stats directives

    This function not only does counting and aggregating. It also groups the result by the
    individual distinct values.

    Examples:

        When no Stats directives are present, we pass through the result

            >>> evaluate_stats("", [], [{'state': 1}, {'state': 2}])
            [{'state': 1}, {'state': 2}]

        Whenever Stats directives are present, we evaluate and reduce the result

            >>> evaluate_stats("Stats: sum state", [], [{'state': 1}, {'state': 2}])
            [{'stat_1': 3}]

            >>> evaluate_stats("Stats: avg state", [], [{'state': 0}, {'state': 10}])
            [{'stat_1': 5}]

            >>> evaluate_stats("Stats: min state", [], [{'state': 0}, {'state': 10}])
            [{'stat_1': 0}]

            >>> evaluate_stats("Stats: max state", [], [{'state': 0}, {'state': 10}])
            [{'stat_1': 10}]

        Counting directives are also honored

            >>> evaluate_stats("Stats: state > 0", [], [{'state': 1}, {'state': 2}, {'state': 1}])
            [{'stat_1': 3}]

        Multiple counting directives are evaluated independently, into one row

            >>> evaluate_stats("Stats: state > 0\\nStats: state >= 2", [],
            ...                [{'state': 1}, {'state': 2}, {'state': 1}])
            [{'stat_1': 3, 'stat_2': 1}]

        Combinators replace the counting directives they combine

            >>> evaluate_stats("Stats: state > 0\\nStats: state != 2\\nStatsAnd: 2", [],
            ...                [{'state': 1}, {'state': 2}, {'state': 1}])
            [{'stat_1': 2}]

            >>> evaluate_stats("Stats: state = 0\\nStats: state = 2\\nStatsOr: 2\\nStats: state = 1",
            ...                [], [{'state': 0}, {'state': 2}, {'state': 1}])
            [{'stat_1': 2, 'stat_2': 1}]

        A negation replaces the counting directive before it

            >>> evaluate_stats("Stats: state = 2\\nStatsNegate:\\nStats: state = 0\\nStatsNegate:",
            ...                [], [{'state': 0}, {'state': 2}, {'state': 2}])
            [{'stat_1': 1, 'stat_2': 2}]

        Only counting directives combine

            >>> evaluate_stats("Stats: sum state\\nStats: state = 0\\nStatsAnd: 2", [],
            ...                [{'state': 0}])
            Traceback (most recent call last):
            ...
            cmk.livestatus_client._connection.LivestatusTestingError: Stats combinators combine counting directives only.

        Non-contiguous results don't throw the grouper off-track.

            >>> evaluate_stats("Stats: state = 0", ['site'], [
            ...     {'site': 'a', 'state': 0},  # <- !
            ...     {'site': 'b', 'state': 0},
            ...     {'site': 'a', 'state': 1},  # <- !
            ...     {'site': 'b', 'state': 0},
            ...     {'site': 'b', 'state': 1},
            ... ])
            [{'site': 'a', 'stat_1': 1}, {'site': 'b', 'stat_1': 2}]

    Args:
        query:
            A livestatus query, with or without stats attached.

        columns:
            A list of columns as strings.

        result:
            A result set.

    Returns:
        A grouped result set.

    """
    return _aggregate(_stats_reducers(query), columns, result)


def _aggregate(
    reducers: list[ReduceFunc], columns: list[ColumnName], result: ResultList
) -> ResultList:
    if not reducers:
        return result

    def key_func(entry: Mapping[str, Any]) -> tuple:
        return tuple((field, entry[field]) for field in columns)

    def stats_of(group: list[ResultEntry]) -> dict[str, Any]:
        return {f"stat_{count}": reducer(group) for count, reducer in enumerate(reducers, start=1)}

    if not columns:
        return [stats_of(result)]
    # We group by all distinct field values explicitly referenced in Columns:
    return [
        {**dict(key), **stats_of(list(group))}
        for key, group in itertools.groupby(sorted(result, key=key_func), key=key_func)
    ]


def _stats_reducers(query: str) -> list[ReduceFunc]:
    """One reducer per Stats column, after the combinators have folded their operands."""
    stack: list[ReduceFunc] = []
    for line in query.split("\n"):
        if line.startswith("Stats: "):
            stack.append(make_reducer_func(line))
        elif line.startswith(("StatsAnd: ", "StatsOr: ")):
            combinator, operand_count = line.split(": ", 1)
            operands = [_counting_operand(stack.pop()) for _ in range(int(operand_count))]
            stack.append(_combined(all if combinator == "StatsAnd" else any, operands))
        elif line.startswith("StatsNegate:"):
            stack.append(_negated(_counting_operand(stack.pop())))
    return stack


class _CountingColumn:
    def __init__(self, predicate: FilterKeyFunc) -> None:
        self.predicate = predicate

    def __call__(self, result: list[ResultEntry]) -> int:
        return sum(self.predicate(entry) for entry in result)


def _combined(
    combine: Callable[[Iterable[bool]], bool], operands: list[FilterKeyFunc]
) -> _CountingColumn:
    return _CountingColumn(lambda entry: combine(operand(entry) for operand in operands))


def _negated(operand: FilterKeyFunc) -> _CountingColumn:
    return _CountingColumn(lambda entry: not operand(entry))


def _counting_operand(column: ReduceFunc) -> FilterKeyFunc:
    if not isinstance(column, _CountingColumn):
        raise LivestatusTestingError("Stats combinators combine counting directives only.")
    return column.predicate


def make_reducer_func(line: str) -> ReduceFunc:
    """

    >>> make_reducer_func("Stats: avg field")([{'field': 1}, {'field': 6}])
    3.5

    >>> make_reducer_func("Stats: field = 1")([{'field': 1}, {'field': 1}])
    2

    >>> make_reducer_func("Stats: field >= 1")([{'field': 2}, {'field': 1}])
    2

    Args:
        line:

    Returns:

    """
    # As described in https://docs.checkmk.com/master/en/livestatus_references.html#stats
    aggregators: dict[str, ReduceFunc] = {
        "avg": statistics.mean,
        "sum": sum,
        "min": min,
        "max": max,
        "std": statistics.stdev,
        "suminv": lambda x: 1 / sum(x),
        "avginv": lambda x: 1 / statistics.mean(x),
    }

    def _reducer(_func: ReduceFunc, make_value: Callable[[ResultEntry], Any]) -> ReduceFunc:
        def _reduce(result: list[Any]) -> Any:
            return _func([make_value(entry) for entry in result])

        return _reduce

    expr = line.split("Stats: ", 1)[1]
    parts = expr.split(None, 3)
    if len(parts) == 2:
        # Build a statistics function
        func_name, field_name = parts
        func = _reducer(aggregators[func_name], operator.itemgetter(field_name))
    elif len(parts) == 3:
        # Build a counting function
        field_name, op, value = parts
        func = _CountingColumn(_comparison_function(field_name, op, [value]))
    else:
        raise LivestatusTestingError(f"Unknown Stats line: {line}")

    return func


def evaluate_filter(query: str, result: ResultList) -> ResultList:
    """Filter a list of dictionaries according to the filters of a LiveStatus query.

    The filters will be extracted from the query. And:, Or: and Negate: directives are also
    supported.

    Currently, only standard "Filter:" directives are supported, not StatsFilter: etc.

    Args:
        query:
            A LiveStatus query as a string.

        result:
            A list of dictionaries representing a LiveStatus table. The keys need to match the
            columns of the LiveStatus query. A mismatch will lead to, at least, a KeyError.

    Examples:

        >>> q = "GET hosts\\nFilter: name = heute"
        >>> data = [{'name': 'heute', 'state': 0}, {'name': 'morgen', 'state': 1}]
        >>> evaluate_filter(q, data)
        [{'name': 'heute', 'state': 0}]

        >>> q = "GET hosts\\nFilter: name = heute\\nFilter: state > 0"
        >>> evaluate_filter(q, data)
        []

        >>> q = "GET hosts\\nFilter: name = heute\\nFilter: state > 0\\nAnd: 2"
        >>> evaluate_filter(q, data)
        []

        >>> q = "GET hosts\\nFilter: name = heute\\nFilter: state = 0"
        >>> evaluate_filter(q, data)
        [{'name': 'heute', 'state': 0}]

        >>> q = "GET hosts\\nFilter: name = heute\\nFilter: state = 0\\nAnd: 2"
        >>> evaluate_filter(q, data)
        [{'name': 'heute', 'state': 0}]

        >>> q = "GET hosts\\nFilter: name = heute\\nFilter: state > 0\\nOr: 2"
        >>> evaluate_filter(q, data)
        [{'name': 'heute', 'state': 0}, {'name': 'morgen', 'state': 1}]

        >>> q = "GET hosts\\nFilter: name = heute\\nNegate:\\nFilter: state > 0\\nAnd: 2"
        >>> evaluate_filter(q, data)
        [{'name': 'morgen', 'state': 1}]

        >>> q = "GET hosts\\nFilter: name ~ heu"
        >>> evaluate_filter(q, data)
        [{'name': 'heute', 'state': 0}]

    Returns:
        The filtered list of dictionaries.

    """
    filters = []
    for line in query.split("\n"):
        if line.startswith("Filter:"):
            filters.append(make_filter_func(line))
        elif line.startswith(("And:", "Or:")):
            op, count_ = line.split(" ", 1)
            count = int(count_)
            filters, params = filters[:-count], filters[-count:]
            filters.append(COMBINATORS[op](params))
        elif line.startswith("Negate:"):
            filters.append(not_(filters.pop()))

    if not filters:
        # No filtering requested. Dump all the data.
        return result

    # Implicit "And", as this is supported by Livestatus.
    if len(filters) > 1:
        filters = [and_(filters)]

    assert len(filters) == 1
    return [entry for entry in result if filters[0](entry)]


def and_(filters: list[FilterKeyFunc]) -> FilterKeyFunc:
    """Combines multiple filters via a logical AND.

    Args:
        filters:
            A list of filter functions.

    Returns:
        True if all filters return True, else False.

    Examples:

        >>> and_([lambda x: True, lambda x: False])({})
        False

        >>> and_([lambda x: True, lambda x: True])({})
        True

    """

    def _and_impl(entry: dict[str, Any]) -> bool:
        return all(filt(entry) for filt in filters)

    return _and_impl


def or_(filters: list[FilterKeyFunc]) -> FilterKeyFunc:
    """Combine multiple filters via a logical OR.

    Args:
        filters:
            A list of filter functions.

    Returns:
        True if any of the filters returns True, else False

    Examples:

        >>> or_([lambda x: True, lambda x: False])({})
        True

        >>> or_([lambda x: False, lambda x: False])({})
        False

    """

    def _or_impl(entry: dict[str, Any]) -> bool:
        return any(filt(entry) for filt in filters)

    return _or_impl


def not_(filt: FilterKeyFunc) -> FilterKeyFunc:
    """Negate a filter, as "Negate:" does for the filter on top of the stack.

    Examples:

        >>> not_(lambda x: True)({})
        False

    """

    def _not_impl(entry: dict[str, Any]) -> bool:
        return not filt(entry)

    return _not_impl


COMBINATORS: dict[str, Callable[[list[FilterKeyFunc]], FilterKeyFunc]] = {
    "And:": and_,
    "Or:": or_,
}
"""A dict of logical combinator helper functions."""


def cast_down(op: OperatorFunc) -> OperatorFunc:
    """Cast the second argument to the type of the first argument, then compare.

    No explicit checking for compatibility is done. You'll get a ValueError or a TypeError
    (depending on the type) if such a cast is not possible.
    """

    def _casting_op(a: Any, b: Any) -> bool:
        t = type(a)
        return op(a, t(b))

    return _casting_op


def match_regexp(string_: str, regexp: str) -> bool:
    """

    Args:
        string_: The string to check.
        regexp: The regexp to use against the string.

    Returns:
        A boolean.

    Examples:

        >>> match_regexp("heute", "heu")
        True

        >>> match_regexp("heute", " heu")
        False

        >>> match_regexp("heute", ".*")
        True

        >>> match_regexp("heute", "morgen")
        False

    """
    return bool(re.match(regexp, string_))


OPERATORS: dict[str, OperatorFunc] = {
    "=": cast_down(operator.eq),
    "!=": cast_down(operator.ne),
    ">": cast_down(operator.gt),
    "<": cast_down(operator.lt),
    ">=": cast_down(operator.ge),
    "<=": cast_down(operator.le),
    "~": match_regexp,
    "~~": operator.contains,
}
"""A dict of all implemented comparison operators."""

LIST_OPERATORS: dict[str, OperatorFunc] = {
    ">=": lambda values, value: value in values,
    "<": lambda values, value: value not in values,
    "~": lambda values, value: any(re.search(value, v) for v in values),
    "~~": lambda values, value: any(re.search(value, v, re.IGNORECASE) for v in values),
}
"""The comparison operators with their own meaning on a list column: contains, lacks, and
any element matches the regex (case-sensitive, case-insensitive)."""

_QUOTED_DICT_ENTRY = re.compile(r"'((?:[^']|'')*)' '((?:[^']|'')*)'")


def _dict_entry(key_and_value: str) -> tuple[str, str]:
    """Split the operand of a filter on a dict column into its key and value.

    Examples:

        >>> _dict_entry("'cmk/rmk/type' 'test'")
        ('cmk/rmk/type', 'test')

        >>> _dict_entry("'it''s' 'a value'")
        ("it's", 'a value')

        >>> _dict_entry("cmk/site heute")
        ('cmk/site', 'heute')

    """
    if (match := _QUOTED_DICT_ENTRY.fullmatch(key_and_value)) is not None:
        key, value = match.groups()
        return key.replace("''", "'"), value.replace("''", "'")
    key, _separator, value = key_and_value.partition(" ")
    return key, value


DICT_OPERATORS: dict[str, OperatorFunc] = {
    "=": lambda entries, value: _dict_entry(value) in entries.items(),
    "!=": lambda entries, value: _dict_entry(value) not in entries.items(),
}
"""The comparison operators with their own meaning on a dict column: has entry, lacks entry."""


def make_filter_func(line: str) -> FilterKeyFunc:
    """Make a filter-function from a LiveStatus-query filter row.

    Args:
        line:
            A LiveStatus filter row.

    Returns:
        A function which checks an entry against the filter.

    Examples:

        Check for some concrete values:

            >>> f = make_filter_func("Filter: name = heute")
            >>> f({'name': 'heute'})
            True

            >>> f({'name': 'morgen'})
            False

            >>> f({'name': ' heute '})
            False

        Check for empty values:

            >>> f = make_filter_func("Filter: name = ")
            >>> f({'name': ''})
            True

            >>> f({'name': 'heute'})
            False

        Ints work as well:

            >>> f = make_filter_func("Filter: state = 0")
            >>> f({'state': 0})
            True

            >>> f({'state': 1})
            False

        If not implemented, yell:

            >>> f = make_filter_func("Filter: name !! heute")
            Traceback (most recent call last):
            ...
            cmk.livestatus_client._connection.LivestatusTestingError: Operator '!!' not \
implemented. Please check docs or implement.


    """
    field_name, op, *value = line[7:].split(None, 2)  # strip Filter: as len("Filter:") == 7
    if op not in OPERATORS:
        raise LivestatusTestingError(
            f"Operator {op!r} not implemented. Please check docs or implement."
        )

    # For checking empty values. In this case an empty list.
    if not value:
        value = [""]

    return _comparison_function(field_name, op, value)


def _comparison_function(field_name: str, op: Operator, value: list[Any]) -> FilterKeyFunc:
    """Create a comparison function

    Examples:

        >>> _comparison_function("foo", "=", ["1"])({'foo': 1})
        True

        >>> _comparison_function("foo", ">", ["1"])({'foo': 1})
        False

        >>> _comparison_function("foo", ">", ["1"])({})
        Traceback (most recent call last):
        ...
        KeyError: 'foo'

        >>> _comparison_function("labels", "=", ["'os' 'linux'"])({'labels': {'os': 'linux'}})
        True

        >>> _comparison_function("labels", "!=", ["'os' 'linux'"])({'labels': {'os': 'linux'}})
        False

    Args:
        field_name:
            The field, to which the value shall be compared

        op:
            The operator with which to compare

        value:
            The value to compare against

    Returns:
        A function which take a dictionary and returns a boolean.

    """

    def _apply_op(entry: ResultEntry) -> bool:
        field_value = entry[field_name]
        if isinstance(field_value, list) and op in LIST_OPERATORS:
            return LIST_OPERATORS[op](field_value, *value)
        if isinstance(field_value, dict) and op in DICT_OPERATORS and value != [""]:
            return DICT_OPERATORS[op](field_value, *value)
        return OPERATORS[op](field_value, *value)

    return _apply_op


def _column_of_query(query: str) -> list[ColumnName] | None:
    """Figure out the queried columns from a LiveStatus query.

    Args:
        query:
            A LiveStatus query as a string.

    Returns:
        A list of column names referenced by the query. This may also include generated columns
        by Stats headers.

    Examples:

        >>> _column_of_query('GET hosts\\nColumns: name status alias\\nFilter: name = foo')
        ['name', 'status', 'alias']

        >>> _column_of_query('GET hosts\\nFilter: name = foo')

    """
    for line in query.split("\n"):
        if line.startswith("Columns:"):
            return line[8:].split()  # len("Columns:") == 8

    return None


def _table_of_query(query: str) -> TableName | None:
    """Figure out a table from a LiveStatus query.

    Args:
        query:
            A LiveStatus query as a string.

    Returns:
        The table name referenced by the LiveStatus query.

    Examples:

        >>> _table_of_query("GET hosts\\nColumns: name\\nFilter: name = foo")
        'hosts'

        >>> _table_of_query("GET     hosts\\nColumns: name\\nFilter: name = foo")
        'hosts'

        >>> _table_of_query("GET\\n")

    """
    lines = query.split("\n")
    if lines and lines[0].startswith("GET "):
        return lines[0].split(None, 1)[1]

    return None


def _unpack_headers(query: str) -> dict[str, str]:
    r"""Unpack and normalize headers from a string.

    Examples:

        >>> _unpack_headers("GET hosts\nColumnHeaders: off")
        {'ColumnHeaders': 'off'}

        >>> _unpack_headers("ColumnHeaders: off\nResponseFormat: fixed16")
        {'ColumnHeaders': 'off', 'ResponseFormat': 'fixed16'}

        >>> _unpack_headers("Foobar!")
        {}

    Args:
        query:
            Query as a string.

    Returns:
        Headers of query as a dict.

    """
    unpacked = {}
    for header in query.split("\n"):
        if header.startswith("GET "):
            continue
        if ": " not in header:
            continue
        if not header:
            continue
        key, value = header.split(": ", 1)
        unpacked[key] = value.lstrip(" ")
    return unpacked


@contextmanager
def mock_livestatus_communication() -> Iterator[MockLiveStatusConnection]:
    live = MockLiveStatusConnection()
    with (
        mock.patch(
            "cmk.livestatus_client.MultiSiteConnection.expect_query",
            new=live.expect_query,
            create=True,
        ),
        mock.patch(
            "cmk.livestatus_client.SingleSiteConnection._create_socket", new=live.create_socket
        ),
    ):
        yield live


def mock_site_configurations(site_names: Iterable[SiteName]) -> SiteConfigurations:
    """Local sites as a multi-site connection needs them to talk to the mock."""
    return SiteConfigurations(
        {
            SiteId(site_name): SiteConfiguration(
                id=SiteId(site_name),
                alias=f"Local site {site_name}",
                socket="unix:",
                disable_wato=True,
                disabled=False,
                insecure=False,
                url_prefix=f"/{site_name}/",
                multisiteurl="",
                persist=False,
                replicate_ec=False,
                replicate_mkps=False,
                replication=None,
                timeout=5,
                user_login=True,
                proxy=None,
                user_attribute_sync_connections="all",
                status_host=None,
                message_broker_port=5672,
                is_trusted=False,
            )
            for site_name in site_names
        }
    )


# This function is used extensively in doctests. If we moved the tests to regular pytest tests, we
# could make use of existing fixtures and simplify all this. When looking at the doctests in
# cmk/utils/livestatus_helpers/queries.py it looks like many of then should better be unit tests.
@contextmanager
def expect_single_query(
    query: str = "",
    match_type: MatchType = "loose",
    expect_status_query: bool = False,
    tables: Mapping[TableName, ResultList] | None = None,
) -> Iterator[MultiSiteConnection]:
    """A simplified testing context manager.

    Args:
        query:
            A livestatus query.

        match_type:
            Either 'strict', 'loose' or 'ellipsis'. Default is 'loose'.

        expect_status_query:
            If the query of the status table (which Checkmk does when calling cmk.gui.sites.live())
            should be expected. Defaults to False.

        tables:
            Row data to seed before the query runs, replacing the default table data (for the
            first configured site only; other sites stay empty). Use this when a test needs to
            assert on values computed from the response rather than just the query text.

    Returns:
        A context manager.

    Examples:

        >>> with expect_single_query("GET hosts") as _live:
        ...    _ = _live.query("GET hosts")

    """
    with mock_livestatus_communication() as mock_live:
        for table_name, table_data in (tables or {}).items():
            mock_live.add_table(table_name, table_data)
        if query:
            mock_live.expect_query(query, match_type=match_type)
        with mock_live(expect_status_query):
            yield MultiSiteConnection(sites=mock_site_configurations(mock_live.sites))
