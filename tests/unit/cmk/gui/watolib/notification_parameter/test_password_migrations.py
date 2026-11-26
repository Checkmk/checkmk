#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest
from pytest import MonkeyPatch

from cmk.events.notify_types import CheckmkPassword
from cmk.gui.watolib.notification_parameter import (
    migrate_ilert_api_key_to_password,
    migrate_routing_key_to_password,
)
from cmk.utils import password_store


@pytest.mark.parametrize(
    "old_value, new_value",
    [
        pytest.param(
            ("routing_key", "pagerduty-key"),
            ("cmk_postprocessed", "explicit_password", ("uuid1234", "pagerduty-key")),
            id="explicit routing key",
        ),
        pytest.param(
            ("store", "pagerduty_key"),
            ("cmk_postprocessed", "stored_password", ("pagerduty_key", "")),
            id="routing key from the password store",
        ),
        pytest.param(
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "pagerduty-key")),
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "pagerduty-key")),
            id="already migrated",
        ),
    ],
)
def test_migrate_routing_key_to_password(
    old_value: object, new_value: CheckmkPassword, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(password_store, "ad_hoc_password_id", lambda: "uuid1234")

    assert migrate_routing_key_to_password(old_value) == new_value


@pytest.mark.parametrize(
    "old_value, new_value",
    [
        pytest.param(
            ("ilert_api_key", "ilert-key"),
            ("cmk_postprocessed", "explicit_password", ("uuid1234", "ilert-key")),
            id="explicit API key",
        ),
        pytest.param(
            ("store", "ilert_key"),
            ("cmk_postprocessed", "stored_password", ("ilert_key", "")),
            id="API key from the password store",
        ),
        pytest.param(
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "ilert-key")),
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "ilert-key")),
            id="already migrated",
        ),
    ],
)
def test_migrate_ilert_api_key_to_password(
    old_value: object, new_value: CheckmkPassword, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(password_store, "ad_hoc_password_id", lambda: "uuid1234")

    assert migrate_ilert_api_key_to_password(old_value) == new_value
