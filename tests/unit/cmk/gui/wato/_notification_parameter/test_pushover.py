#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from typing import Literal

import pytest

from cmk.events.notify_types import CheckmkPassword
from cmk.gui.form_specs import get_visitor, RawFrontendData, VisitorOptions
from cmk.gui.wato._notification_parameter._pushover import (
    _migrate_to_priority,
    form_spec,
)
from cmk.gui.watolib.notification_parameter import migrate_text_to_password
from cmk.utils import password_store


@pytest.mark.parametrize(
    "old_priority, new_priority",
    [
        pytest.param(
            "0",
            ("normal", None),
            id="Normal",
        ),
        pytest.param(
            {
                "priority": "2",
                "retry": 0,
                "expire": 0,
                "receipts": "ergerahtrehrthrthrhrhaergherhtgrsth",
            },
            ("emergency", (0.0, 0.0, "ergerahtrehrthrthrhrhaergherhtgrsth")),
            id="Emergency",
        ),
        pytest.param(
            {
                "priority": "2",
                "retry": 0,
                "expire": 0,
            },
            ("emergency", (0.0, 0.0)),
            id="Emergency (without receipts)",
        ),
    ],
)
def test__migrate_to_priority(
    old_priority: tuple[str, None] | dict[str, int | str] | str,
    new_priority: tuple[str, None] | tuple[Literal["emergency"], tuple[float, float, str]],
) -> None:
    assert _migrate_to_priority(old_priority) == new_priority


_API_KEY = "azGDORePK8gMaC0QOYAMyEEuzJnyUi"


@pytest.mark.parametrize(
    "old_value, new_value",
    [
        pytest.param(
            _API_KEY,
            ("cmk_postprocessed", "explicit_password", ("uuid1234", _API_KEY)),
            id="API key as text",
        ),
        pytest.param(
            ("cmk_postprocessed", "stored_password", ("pushover_key", "")),
            ("cmk_postprocessed", "stored_password", ("pushover_key", "")),
            id="already migrated",
        ),
    ],
)
def test_migrate_text_to_password(
    old_value: object, new_value: CheckmkPassword, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(password_store, "ad_hoc_password_id", lambda: "uuid1234")

    assert migrate_text_to_password(old_value) == new_value


def _api_key_messages(api_key: list[object]) -> list[str]:
    visitor = get_visitor(form_spec(), VisitorOptions(migrate_values=True, mask_values=False))
    return [
        m.message
        for m in visitor.validate(RawFrontendData({"api_key": api_key}))
        if m.location == ["api_key"]
    ]


@pytest.mark.parametrize(
    "api_key",
    [
        pytest.param(["explicit_password", "", _API_KEY, False], id="explicit"),
        pytest.param(["stored_password", "pushover_key", "", False], id="password store"),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_valid_api_key_is_accepted(api_key: list[object]) -> None:
    assert _api_key_messages(api_key) == []


@pytest.mark.usefixtures("request_context")
def test_invalid_api_key_is_rejected() -> None:
    assert _api_key_messages(["explicit_password", "", "too-short", False])
