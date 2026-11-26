#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Migrations of notification parameter secrets to the password format

The form specs of the notification methods migrate with them, and the REST API converts the
secrets with them before it masks the passwords.
"""

from cmk.events.notify_types import CheckmkPassword
from cmk.rulesets.v1.form_specs import migrate_to_password
from cmk.utils import password_store


def migrate_text_to_password(value: object) -> CheckmkPassword:
    """Migrate a secret that was configured as plain text"""
    match value:
        case str(secret):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), secret),
            )
        case _:
            return migrate_to_password(value)


def migrate_webhook_url_to_password(value: object) -> CheckmkPassword:
    """Migrate a webhook URL entered explicitly or taken from the password store

    The URL contains the credentials for the webhook, so it is a password.
    """
    match value:
        case ("webhook_url", str(url)):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), url),
            )
        case _:
            return migrate_to_password(value)


def migrate_routing_key_to_password(value: object) -> CheckmkPassword:
    """Migrate a PagerDuty routing key entered explicitly or taken from the password store"""
    match value:
        case ("routing_key", str(routing_key)):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), routing_key),
            )
        case _:
            return migrate_to_password(value)


def migrate_ilert_api_key_to_password(value: object) -> CheckmkPassword:
    """Migrate an ilert API key entered explicitly or taken from the password store"""
    match value:
        case ("ilert_api_key", str(api_key)):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), api_key),
            )
        case _:
            return migrate_to_password(value)
