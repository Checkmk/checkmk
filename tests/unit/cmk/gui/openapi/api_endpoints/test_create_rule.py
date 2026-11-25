#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import pytest

from tests.testlib.unit.rest_api_client import ClientRegistry


@pytest.mark.parametrize(
    "value_raw",
    [
        pytest.param("{'cpu_percent':", id="syntax-error"),
        pytest.param("{[1]: 2}", id="unhashable-key"),
    ],
)
def test_a_value_raw_that_is_no_python_literal_is_rejected(
    clients: ClientRegistry, value_raw: str
) -> None:
    resp = clients.Rule.create(
        ruleset="checkgroup_parameters:azure_v2_databases_cpu",
        value_raw=value_raw,
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
