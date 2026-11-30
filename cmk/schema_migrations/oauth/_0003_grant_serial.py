#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from sqlite3 import Connection
from typing import override

from cmk.schema_manager import Revision

# The user's serial when the grant started. A change of the serial (password
# change, lock, ...) ends the grant. Nullable: grants started before this
# revision end at the next cleanup.
_GRANT_SERIAL_SQL = "ALTER TABLE grants ADD COLUMN serial INTEGER"


class GrantSerial(Revision[Connection]):
    id = "0003"

    @override
    def upgrade(self, connection: Connection) -> None:
        connection.execute(_GRANT_SERIAL_SQL)
