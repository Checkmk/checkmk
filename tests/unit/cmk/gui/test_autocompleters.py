#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from http import HTTPStatus

from cmk.ccc.user import UserId
from cmk.livestatus_client.testing import MockLiveStatusConnection
from tests.testlib.unit.gui.web_test_app import WebTestAppForCMK


def test_the_label_autocompleter_asks_the_core_only_for_the_labels_a_user_may_see(
    logged_in_wsgi_app: WebTestAppForCMK,
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    mock_livestatus.set_sites(["NO_SITE"])
    mock_livestatus.add_table("labels", [])
    mock_livestatus.expect_query(f"GET labels\nColumns: name value\nAuthUser: {with_user[0]}")
    request = json.dumps({"ident": "label", "value": "", "params": {"world": "core"}})

    with mock_livestatus(expect_status_query=True):
        logged_in_wsgi_app.post(
            "/NO_SITE/check_mk/ajax_vs_autocomplete.py",
            params={"request": request},
            status=HTTPStatus.OK,
        )
