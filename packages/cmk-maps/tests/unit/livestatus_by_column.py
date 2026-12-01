#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping

import pytest

from cmk.maps.backend.connections import livestatus
from cmk.maps.backend.integrations.checkmk_folders import FolderSkeleton


def connection_by_column(
    monkeypatch: pytest.MonkeyPatch,
    rows: Mapping[str, list[dict[str, object]]],
    queries: list[str],
) -> livestatus.LivestatusConnection:
    """A connection answering each query with the ``rows`` of its table, in the
    columns it asks for.

    A row names its values by column, so a test need not know where the parser
    reads them.
    """
    conn = livestatus.LivestatusConnection(
        socket_path="/var/run/live", host="10.0.0.1", load_folder_perms=FolderSkeleton
    )

    async def _query_with_site(query: str) -> list[tuple[str | None, list[object]]]:
        queries.append(query)
        lines = query.splitlines()
        table = lines[0].removeprefix("GET ")
        columns = next(line for line in lines if line.startswith("Columns:")).split()[1:]
        return [(None, [row.get(c) for c in columns]) for row in rows.get(table, [])]

    monkeypatch.setattr(conn, "_query_with_site", _query_with_site)
    return conn
