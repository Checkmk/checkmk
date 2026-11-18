#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Callable

import pytest
from pytest import MonkeyPatch

from cmk.events.notify_types import CheckmkPassword
from cmk.gui.form_specs import get_visitor, RawFrontendData, VisitorOptions
from cmk.gui.wato._notification_parameter._helpers import migrate_webhook_url_to_password
from cmk.gui.wato._notification_parameter._slack import form_spec as slack_form_spec
from cmk.gui.wato._notification_parameter._victorops import form_spec as victorops_form_spec
from cmk.rulesets.v1.form_specs import Dictionary
from cmk.utils import password_store


@pytest.mark.parametrize(
    "old_value, new_value",
    [
        pytest.param(
            ("webhook_url", "https://hooks.slack.com/services/T00/B00/secret"),
            (
                "cmk_postprocessed",
                "explicit_password",
                ("uuid1234", "https://hooks.slack.com/services/T00/B00/secret"),
            ),
            id="explicit URL",
        ),
        pytest.param(
            ("store", "slack_webhook"),
            ("cmk_postprocessed", "stored_password", ("slack_webhook", "")),
            id="URL from the password store",
        ),
        pytest.param(
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "https://example.com/x")),
            ("cmk_postprocessed", "explicit_password", ("uuid5678", "https://example.com/x")),
            id="already migrated",
        ),
    ],
)
def test_migrate_webhook_url_to_password(
    old_value: tuple[str, ...],
    new_value: CheckmkPassword,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(password_store, "ad_hoc_password_id", lambda: "uuid1234")

    assert migrate_webhook_url_to_password(old_value) == new_value


def test_migrate_webhook_url_to_password_rejects_unknown_values() -> None:
    with pytest.raises(TypeError):
        migrate_webhook_url_to_password(("unknown", "value"))


def _validate_webhook_url(form_spec: Dictionary, webhook_url: list[object]) -> list[str]:
    visitor = get_visitor(form_spec, VisitorOptions(migrate_values=True, mask_values=False))
    return [m.message for m in visitor.validate(RawFrontendData({"webhook_url": webhook_url}))]


@pytest.mark.parametrize(
    "form_spec, webhook_url",
    [
        pytest.param(
            slack_form_spec,
            ["explicit_password", "", "https://hooks.slack.com/services/T00/B00/x", False],
            id="Slack, explicit",
        ),
        pytest.param(
            victorops_form_spec,
            ["explicit_password", "", "https://alert.victorops.com/integrations/x", False],
            id="Splunk On-Call, explicit",
        ),
        pytest.param(
            slack_form_spec,
            ["stored_password", "slack_webhook", "", False],
            id="Slack, password store",
        ),
        pytest.param(
            victorops_form_spec,
            ["stored_password", "victorops_webhook", "", False],
            id="Splunk On-Call, password store",
        ),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_valid_webhook_url_is_accepted(
    form_spec: Callable[[], Dictionary], webhook_url: list[object]
) -> None:
    assert _validate_webhook_url(form_spec(), webhook_url) == []


@pytest.mark.parametrize(
    "form_spec, webhook_url",
    [
        pytest.param(slack_form_spec, "http://hooks.slack.com/services/x", id="Slack, no HTTPS"),
        pytest.param(
            victorops_form_spec,
            "https://example.com/integrations/x",
            id="Splunk On-Call, wrong host",
        ),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_invalid_webhook_url_is_rejected(
    form_spec: Callable[[], Dictionary], webhook_url: str
) -> None:
    assert _validate_webhook_url(form_spec(), ["explicit_password", "", webhook_url, False])
