#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Shared Pydantic/FastAPI type aliases for v1 endpoints."""

from typing import Annotated

from fastapi import Path, Query
from pydantic import AfterValidator

from cmk.maps.shared.map_name import MAP_NAME_MAX_LENGTH, MAP_NAME_PATTERN
from cmk.maps.shared.validators import validate_host_name

# Map names end up in filenames (map backgrounds) and as path components
# in Checkmk permission lookups. Restricting the character set here prevents
# path traversal and odd permission-key lookups before the value reaches any
# business logic.
MapName = Annotated[
    str,
    Path(pattern=MAP_NAME_PATTERN, min_length=1, max_length=MAP_NAME_MAX_LENGTH),
]

# Host and service names reach Livestatus "Filter:" lines.
HostNameParam = Annotated[str, Query(), AfterValidator(validate_host_name)]

ServiceNameParam = Annotated[str | None, Query(pattern=r"^[^\x00-\x1f\x7f\x85\u2028\u2029]*$")]
