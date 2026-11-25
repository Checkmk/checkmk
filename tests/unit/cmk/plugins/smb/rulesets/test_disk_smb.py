#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.plugins.smb.rulesets.disk_smb import rule_spec_active_check_disk_smb
from cmk.plugins.smb.server_side_calls.disk_smb import active_check_config
from cmk.rulesets.v1.form_specs import CascadingSingleChoice, Dictionary, List
from cmk.rulesets.v1.form_specs.validators import ValidationError
from cmk.server_side_calls.v1 import HostConfig, IPv4Config, Secret

LEGACY_VALUE = {
    "share": "data$",
    "workgroup": "CORP",
    "host": ("use_parent_host", ""),
    "port": 445,
    "levels": ("fixed", (85.0, 95.0)),
    "auth": {"user": "monitoring", "password": Secret(1)},
}


def _form() -> Dictionary:
    return rule_spec_active_check_disk_smb.parameter_form()


def _migrate(value: object) -> Mapping[str, object]:
    assert (migrate := _form().migrate) is not None
    return migrate(value)


def _migrate_auth(value: object) -> object:
    settings_form = _form().elements["standard_settings"].parameter_form
    assert isinstance(settings_form, Dictionary)
    auth_form = settings_form.elements["auth"].parameter_form
    assert isinstance(auth_form, CascadingSingleChoice)
    assert (migrate := auth_form.migrate) is not None
    return migrate(value)


def _validate_endpoints(endpoints: Sequence[Mapping[str, object]]) -> None:
    endpoints_form = _form().elements["endpoints"].parameter_form
    assert isinstance(endpoints_form, List)
    for validate in endpoints_form.custom_validate or ():
        validate(endpoints)


def test_legacy_value_becomes_one_share_with_standard_settings() -> None:
    assert _migrate(LEGACY_VALUE) == {
        "endpoints": [
            {"service_name": {"prefix": "auto", "name": "$SHARE$"}, "share": "data$"},
        ],
        "standard_settings": {
            "workgroup": "CORP",
            "host": ("use_parent_host", ""),
            "port": 445,
            "levels": ("fixed", (85.0, 95.0)),
            "auth": {"user": "monitoring", "password": Secret(1)},
        },
    }


def test_migrated_rule_keeps_service_name_and_share() -> None:
    legacy_value = {
        "share": "data$",
        "host": ("use_parent_host", ""),
        "levels": ("fixed", (85.0, 95.0)),
    }
    host_config = HostConfig(name="hostname", ipv4_config=IPv4Config(address="0.0.0.1"))

    (command,) = active_check_config(_migrate(legacy_value), host_config)

    assert command.service_description == "SMB Share data"
    assert command.command_arguments[0] == "data$"


def test_migration_is_idempotent() -> None:
    migrated = _migrate(LEGACY_VALUE)

    assert _migrate(migrated) == migrated


@pytest.mark.parametrize(
    "legacy_auth",
    [
        pytest.param(("monitoring", Secret(1)), id="tuple"),
        pytest.param({"user": "monitoring", "password": Secret(1)}, id="dictionary"),
    ],
)
def test_legacy_auth_becomes_credentials_choice(legacy_auth: object) -> None:
    assert _migrate_auth(legacy_auth) == (
        "credentials",
        {"user": "monitoring", "password": Secret(1)},
    )


@pytest.mark.parametrize(
    "auth",
    [
        pytest.param(
            ("credentials", {"user": "monitoring", "password": Secret(1)}), id="credentials"
        ),
        pytest.param(("none", None), id="none"),
    ],
)
def test_auth_migration_is_idempotent(auth: object) -> None:
    assert _migrate_auth(auth) == auth


def test_duplicate_service_names_are_rejected() -> None:
    endpoints = [
        {"service_name": {"prefix": "auto", "name": "$SHARE$"}, "share": "data$"},
        {"service_name": {"prefix": "auto", "name": "data"}, "share": "other"},
    ]

    with pytest.raises(ValidationError):
        _validate_endpoints(endpoints)


def test_distinct_service_names_are_accepted() -> None:
    endpoints = [
        {"service_name": {"prefix": "auto", "name": "$SHARE$"}, "share": "data"},
        {"service_name": {"prefix": "none", "name": "$SHARE$"}, "share": "data"},
    ]

    _validate_endpoints(endpoints)
