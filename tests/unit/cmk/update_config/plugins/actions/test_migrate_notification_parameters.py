#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
from logging import getLogger
from typing import cast, override

import pytest

from cmk.events.notify_types import NotificationParameterID, NotificationParameterSpec
from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
)
from cmk.gui.watolib.notification_parameter import (
    notification_parameter_registry,
    NotificationParameterRegistry,
)
from cmk.gui.watolib.notifications import NotificationParameterConfigFile
from cmk.update_config.plugins.actions.migrate_notification_parameters import (
    migrate_notification_parameters,
)
from cmk.update_config.registry import update_action_registry
from cmk.utils import password_store

_GENERAL = {"description": "Parameter", "comment": "", "docu_url": ""}
_WEBHOOK_URL = "https://hooks.slack.com/services/T00/B00/secret"
_PARAMETER_ID = NotificationParameterID("param_1")


def _parameter(**properties: object) -> dict[str, object]:
    return {"general": _GENERAL, "parameter_properties": properties}


def _save(method: str, parameter: dict[str, object]) -> None:
    NotificationParameterConfigFile().save(
        {method: cast(NotificationParameterSpec, {_PARAMETER_ID: parameter})},
        pprint_value=False,
    )


def _stored_value(method: str, key: str) -> object:
    saved = NotificationParameterConfigFile().load_for_reading()
    properties: object = saved[method][_PARAMETER_ID]["parameter_properties"]
    assert isinstance(properties, dict)
    return properties[key]


@pytest.mark.usefixtures("request_context")
def test_the_update_stores_an_explicit_webhook_url_as_password() -> None:
    _save("slack", _parameter(webhook_url=("webhook_url", _WEBHOOK_URL)))

    update_action_registry["migrate_notification_parameters"](getLogger(), debug=True)

    match _stored_value("slack", "webhook_url"):
        case ("cmk_postprocessed", "explicit_password", (_, url)):
            assert url == _WEBHOOK_URL
        case other:
            pytest.fail(f"Webhook URL is not stored as password: {other!r}")


@pytest.mark.usefixtures("request_context")
def test_the_update_stores_a_webhook_url_from_the_password_store_as_password() -> None:
    _save("msteams", _parameter(webhook_url=("store", "teams_webhook")))

    update_action_registry["migrate_notification_parameters"](getLogger(), debug=True)

    assert _stored_value("msteams", "webhook_url") == (
        "cmk_postprocessed",
        "stored_password",
        ("teams_webhook", ""),
    )


@pytest.mark.usefixtures("request_context")
def test_the_update_stores_an_explicit_legacy_pagerduty_routing_key_as_password() -> None:
    _save(
        "pagerduty",
        _parameter(
            routing_key=("routing_key", "pagerduty-secret-key"),
            webhook_url="https://events.pagerduty.com/v2/enqueue",
        ),
    )

    update_action_registry["migrate_notification_parameters"](getLogger(), debug=True)

    match _stored_value("pagerduty", "routing_key"):
        case ("cmk_postprocessed", "explicit_password", (_, key)):
            assert key == "pagerduty-secret-key"
        case other:
            pytest.fail(f"Routing key is not stored as password: {other!r}")


@pytest.mark.usefixtures("request_context")
def test_the_update_stores_a_legacy_pagerduty_routing_key_from_the_password_store_as_password() -> (
    None
):
    _save(
        "pagerduty",
        _parameter(
            routing_key=("store", "pagerduty_key"),
            webhook_url="https://events.pagerduty.com/v2/enqueue",
        ),
    )

    update_action_registry["migrate_notification_parameters"](getLogger(), debug=True)

    assert _stored_value("pagerduty", "routing_key") == (
        "cmk_postprocessed",
        "stored_password",
        ("pagerduty_key", ""),
    )


@pytest.mark.usefixtures("request_context")
def test_migrated_parameters_are_not_changed() -> None:
    parameters: dict[str, dict[str, object]] = {
        "slack": {
            "param_1": _parameter(
                webhook_url=(
                    "cmk_postprocessed",
                    "explicit_password",
                    (password_store.ad_hoc_password_id(), _WEBHOOK_URL),
                )
            )
        }
    }

    assert not migrate_notification_parameters(
        parameters, notification_parameter_registry, getLogger()
    )


@pytest.mark.usefixtures("request_context")
def test_parameters_of_unknown_methods_are_left_alone() -> None:
    parameters: dict[str, dict[str, object]] = {
        "my_script": {"param_1": _parameter(anything=("webhook_url", "x"))}
    }

    assert not migrate_notification_parameters(
        parameters, notification_parameter_registry, getLogger()
    )
    assert parameters["my_script"]["param_1"] == _parameter(anything=("webhook_url", "x"))


@pytest.mark.parametrize(
    "method, properties",
    [
        pytest.param("slack", {"webhook_url": ("unknown", "s3cret")}, id="Slack"),
        pytest.param(
            "pagerduty",
            {"routing_key": "s3cret", "webhook_url": "https://events.pagerduty.com/v2/enqueue"},
            id="PagerDuty, the error message contains the value",
        ),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_a_parameter_that_cannot_be_migrated_is_kept_and_reported(
    method: str, properties: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    parameters: dict[str, dict[str, object]] = {method: {"param_1": _parameter(**properties)}}

    with caplog.at_level(logging.WARNING):
        assert not migrate_notification_parameters(
            parameters, notification_parameter_registry, getLogger()
        )

    assert parameters[method]["param_1"] == _parameter(**properties)
    assert "param_1" in caplog.text
    assert "s3cret" not in caplog.text


class _RegistryWithBrokenMethod(NotificationParameterRegistry):
    """The notification methods of Checkmk and one whose form spec cannot be built"""

    @override
    def __contains__(self, method: object) -> bool:
        return method == "broken" or method in notification_parameter_registry

    @override
    def form_spec(self, method: str) -> TransformDataForLegacyFormatOrRecomposeFunction:
        if method == "broken":
            raise ValueError("cannot build the form spec")
        return notification_parameter_registry.form_spec(method)


@pytest.mark.usefixtures("request_context")
def test_a_method_whose_form_spec_cannot_be_built_is_skipped_and_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    parameters: dict[str, dict[str, object]] = {
        "broken": {"param_1": _parameter(anything="x")},
        "slack": {"param_2": _parameter(webhook_url=("webhook_url", _WEBHOOK_URL))},
    }

    with caplog.at_level(logging.WARNING):
        assert migrate_notification_parameters(parameters, _RegistryWithBrokenMethod(), getLogger())

    assert parameters["broken"]["param_1"] == _parameter(anything="x")
    assert "broken" in caplog.text
    match parameters["slack"]["param_2"]:
        case {
            "parameter_properties": {"webhook_url": ("cmk_postprocessed", "explicit_password", _)}
        }:
            pass
        case other:
            pytest.fail(f"Webhook URL of another method is not migrated: {other!r}")
