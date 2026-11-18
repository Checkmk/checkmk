#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import socket
from collections.abc import Callable
from typing import Any

from cmk.ccc.site import url_prefix
from cmk.events.notify_types import CheckmkPassword
from cmk.gui.i18n import _
from cmk.rulesets.internal.form_specs import DictGroupExtended, DictionaryGroupLayout
from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    FieldSize,
    FixedValue,
    migrate_to_password,
    String,
)
from cmk.rulesets.v1.form_specs.validators import Url, UrlProtocol
from cmk.utils import password_store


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


def validate_password_text(validator: Callable[[str], object]) -> Callable[[object], object]:
    """Apply a validator of strings to the text of an explicit password

    The validators of a password are called with its text (PasswordVisitor._validate) and again
    with its stored value (stage 3 of FormSpecVisitor.validate). Only the text is a string, so
    the validator is not applied to the stored value.
    """

    def _validate(value: object) -> object:
        if isinstance(value, str):
            return validator(value)
        return None

    return _validate


def notification_macro_help() -> str:
    return _(
        "Here you are allowed to use all macros that are defined in the "
        "notification context.<br>"
        "The most important are:"
        "<ul>"
        "<li><tt>$HOSTNAME$</tt></li>"
        "<li><tt>$SERVICEDESC$</tt></li>"
        "<li><tt>$SERVICESHORTSTATE$</tt></li>"
        "<li><tt>$SERVICEOUTPUT$</tt></li>"
        "<li><tt>$LONGSERVICEOUTPUT$</tt></li>"
        "<li><tt>$SERVICEPERFDATA$</tt></li>"
        "<li><tt>$EVENT_TXT$</tt></li>"
        "</ul>"
    )


# TODO: remove this and replace with the above function, once all callsites are migrated
def notification_macro_help_fs() -> Help:
    return Help(
        "Here you are allowed to use all macros that are defined in the "
        "notification context.<br>"
        "The most important are:"
        "<ul>"
        "<li><tt>$HOSTNAME$</tt></li>"
        "<li><tt>$SERVICEDESC$</tt></li>"
        "<li><tt>$SERVICESHORTSTATE$</tt></li>"
        "<li><tt>$SERVICEOUTPUT$</tt></li>"
        "<li><tt>$LONGSERVICEOUTPUT$</tt></li>"
        "<li><tt>$SERVICEPERFDATA$</tt></li>"
        "<li><tt>$EVENT_TXT$</tt></li>"
        "</ul>"
    )


def local_site_url() -> str:
    return "http://" + socket.gethostname() + url_prefix() + "check_mk/"


def get_url_prefix_setting(
    is_cloud: bool = False, default_value: str = "automatic_https", group_title: str | None = None
) -> DictElement[Any]:
    return DictElement(
        group=DictGroupExtended(
            title=Title(group_title)  # astrein: disable=localization
            if group_title
            else None,
            layout=DictionaryGroupLayout.vertical,
        ),
        parameter_form=CascadingSingleChoice(
            title=Title("URL prefix for links to Checkmk"),
            help_text=Help(
                "If you use <b>Automatic HTTP/s</b>, the URL prefix for "
                "host and service links within the notification is filled "
                "automatically. If you specify an URL prefix here, then "
                "several parts of the notification are armed with hyperlinks "
                "to your Checkmk GUI. In both cases, the recipient of the "
                "notification can directly visit the host or service in "
                "question in Checkmk. Specify an absolute URL including the "
                "<tt>.../check_mk/</tt>."
            ),
            elements=[
                CascadingSingleChoiceElement(
                    name="automatic_http",
                    title=Title("Automatic HTTP"),
                    parameter_form=FixedValue(
                        value=None,
                    ),
                ),
                CascadingSingleChoiceElement(
                    name="automatic_https",
                    title=Title("Automatic HTTPs"),
                    parameter_form=FixedValue(
                        value=None,
                    ),
                ),
                CascadingSingleChoiceElement(
                    name="manual",
                    title=Title("Specify URL prefix"),
                    parameter_form=String(
                        prefill=DefaultValue(local_site_url()),
                        custom_validate=[Url([UrlProtocol.HTTP, UrlProtocol.HTTPS])],
                        field_size=FieldSize.LARGE,
                    ),
                ),
            ],
            migrate=_migrate_url_prefix,
            prefill=DefaultValue(default_value),
        ),
        render_only=is_cloud,
    )


def _migrate_url_prefix(p: object) -> tuple[str, str | None]:
    if isinstance(p, tuple):
        return p

    if isinstance(p, str):
        return ("manual", p)

    if isinstance(p, dict):
        for key, value in p.items():
            if key == "manual":
                return (key, value)
            return (f"{key}_{value}", None)

    raise ValueError(f"Invalid format for URL prefix: {p}")
