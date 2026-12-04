#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus

from cmk.gui.monitor.command import SitesUnreachableError
from cmk.gui.openapi.utils import ProblemException


@contextmanager
def sites_unreachable_as_bad_gateway() -> Iterator[None]:
    """Answer with 502, naming each site and its error, when the sites of the objects asked for
    did not answer. Use it as a decorator of an endpoint's handler."""
    try:
        yield
    except SitesUnreachableError as error:
        raise ProblemException(
            status=HTTPStatus.BAD_GATEWAY,
            title="Site not reachable",
            detail="; ".join(
                f"Site {site_id}: {message}" for site_id, message in error.errors.items()
            ),
        ) from None
