#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.events.notify_types import CheckmkPassword
from cmk.gui.form_specs.unstable.legacy_converter import Tuple
from cmk.gui.http import request
from cmk.rulesets.internal.form_specs import InternalProxy, migrate_to_internal_proxy
from cmk.rulesets.v1 import Help, Message, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    Dictionary,
    FixedValue,
    migrate_to_password,
    Password,
    SingleChoice,
    SingleChoiceElement,
    String,
    TimeMagnitude,
    TimeSpan,
)
from cmk.rulesets.v1.form_specs.validators import MatchRegex
from cmk.utils import password_store

from ._helpers import get_url_prefix_setting, validate_password_text


def migrate_api_key_to_password(value: object) -> CheckmkPassword:
    """Migrate an API key that was configured as plain text"""
    match value:
        case str(api_key):
            return (
                "cmk_postprocessed",
                "explicit_password",
                (password_store.ad_hoc_password_id(), api_key),
            )
        case _:
            return migrate_to_password(value)


def form_spec() -> Dictionary:
    return Dictionary(
        title=Title("Push notification parameters"),
        elements={
            "api_key": DictElement(
                parameter_form=Password(
                    title=Title("API key"),
                    help_text=Help(
                        "You need to provide a valid API key to be able to send push notifications "
                        'using Pushover. Register and login to <a href="https://www.pushover.net" '
                        'target="_blank">Pushover</a>, then create your Checkmk installation as '
                        "application and obtain your API key."
                    ),
                    migrate=migrate_api_key_to_password,
                    custom_validate=[
                        validate_password_text(
                            MatchRegex(
                                regex="^[a-zA-Z0-9]{30,40}$",
                                error_msg=Message("Invalid API key"),
                            )
                        ),
                    ],
                ),
                required=True,
            ),
            "recipient_key": DictElement(
                parameter_form=String(
                    title=Title("User / Group Key"),
                    help_text=Help(
                        "Configure the user or group to receive the notifications by providing "
                        "the user or group key here. The key can be obtained from the Pushover "
                        "website."
                    ),
                    custom_validate=[
                        MatchRegex(
                            regex="^[a-zA-Z0-9]{30,40}$",
                            error_msg=Message("Invalid user / group key"),
                        ),
                    ],
                ),
                required=True,
            ),
            "url_prefix": get_url_prefix_setting(
                default_value="automatic_https" if request.is_ssl_request else "automatic_http",
            ),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(
                    migrate=migrate_to_internal_proxy,
                ),
            ),
            "priority": DictElement(
                parameter_form=CascadingSingleChoice(
                    title=Title("Priority"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="emergency",
                            title=Title(
                                "Emergency: repeat push notification in intervals till expiry time."
                            ),
                            parameter_form=Tuple(
                                elements=[
                                    TimeSpan(
                                        title=Title("Retry time"),
                                        displayed_magnitudes=[
                                            TimeMagnitude.DAY,
                                            TimeMagnitude.HOUR,
                                            TimeMagnitude.MINUTE,
                                            TimeMagnitude.SECOND,
                                        ],
                                    ),
                                    TimeSpan(
                                        title=Title("Expire time"),
                                        displayed_magnitudes=[
                                            TimeMagnitude.DAY,
                                            TimeMagnitude.HOUR,
                                            TimeMagnitude.MINUTE,
                                            TimeMagnitude.SECOND,
                                        ],
                                    ),
                                    String(
                                        title=Title("Receipt"),
                                        help_text=Help(
                                            "The receipt can be used to periodically poll receipts API to get "
                                            "the status of the notification. "
                                            'See <a href="https://pushover.net/api#receipt" target="_blank">'
                                            "Pushover receipts and callbacks</a> for more information."
                                        ),
                                        custom_validate=[
                                            MatchRegex(
                                                regex="^(?:[a-zA-Z0-9]{30})?$",
                                                error_msg=Message(
                                                    "Minimum length is 30 characters."
                                                ),
                                            ),
                                        ],
                                    ),
                                ]
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="high",
                            title=Title("High: push notification alerts bypass quiet hours"),
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="normal",
                            title=Title("Normal: Regular push notification (default)"),
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="low",
                            title=Title("Low: No sound/vibration but show pop-up"),
                            parameter_form=FixedValue(value=None),
                        ),
                        CascadingSingleChoiceElement(
                            name="lowest",
                            title=Title("Lowest: No notification, update badge number"),
                            parameter_form=FixedValue(value=None),
                        ),
                    ],
                    prefill=DefaultValue("normal"),
                    migrate=_migrate_to_priority,
                ),
            ),
            "sound": DictElement(
                parameter_form=SingleChoice(
                    title=Title("Select sound"),
                    help_text=Help(
                        'See <a href="https://pushover.net/api#sounds" target="_blank">'
                        "Pushover sounds</a> for more information and trying out available sounds."
                    ),
                    elements=[
                        SingleChoiceElement(
                            name="none",
                            title=Title("None (silent)"),
                        ),
                        SingleChoiceElement(
                            name="alien",
                            title=Title("Alien Alarm (long)"),
                        ),
                        SingleChoiceElement(
                            name="bike",
                            title=Title("Bike"),
                        ),
                        SingleChoiceElement(
                            name="bugle",
                            title=Title("Bugle"),
                        ),
                        SingleChoiceElement(
                            name="cashregister",
                            title=Title("Cash register"),
                        ),
                        SingleChoiceElement(
                            name="classical",
                            title=Title("Classical"),
                        ),
                        SingleChoiceElement(
                            name="climb",
                            title=Title("Climb (long)"),
                        ),
                        SingleChoiceElement(
                            name="cosmic",
                            title=Title("Cosmic"),
                        ),
                        SingleChoiceElement(
                            name="echo",
                            title=Title("Pushover Echo (long)"),
                        ),
                        SingleChoiceElement(
                            name="falling",
                            title=Title("Falling"),
                        ),
                        SingleChoiceElement(
                            name="gamelan",
                            title=Title("Gamelan"),
                        ),
                        SingleChoiceElement(
                            name="incoming",
                            title=Title("Incoming"),
                        ),
                        SingleChoiceElement(
                            name="intermission",
                            title=Title("Intermission"),
                        ),
                        SingleChoiceElement(
                            name="magic",
                            title=Title("Magic"),
                        ),
                        SingleChoiceElement(
                            name="mechanical",
                            title=Title("Mechanical"),
                        ),
                        SingleChoiceElement(
                            name="persistent",
                            title=Title("Persistent (long)"),
                        ),
                        SingleChoiceElement(
                            name="pianobar",
                            title=Title("Piano Bar"),
                        ),
                        SingleChoiceElement(
                            name="pushover",
                            title=Title("Pushover"),
                        ),
                        SingleChoiceElement(
                            name="siren",
                            title=Title("Siren"),
                        ),
                        SingleChoiceElement(
                            name="spacealarm",
                            title=Title("Space Alarm"),
                        ),
                        SingleChoiceElement(
                            name="tugboat",
                            title=Title("Tug Boat"),
                        ),
                        SingleChoiceElement(
                            name="updown",
                            title=Title("Up Down (long)"),
                        ),
                        SingleChoiceElement(
                            name="vibrate",
                            title=Title("Vibrate only"),
                        ),
                    ],
                    prefill=DefaultValue("none"),
                ),
            ),
        },
    )


def _migrate_to_priority(value: object) -> tuple[str, object]:
    # Already migrated
    if isinstance(value, tuple):
        return value

    if isinstance(value, dict):
        assert isinstance(value["retry"], int)
        assert isinstance(value["expire"], int)
        if "receipts" not in value:
            return ("emergency", (float(value["retry"]), float(value["expire"])))
        assert isinstance(value["receipts"], str)
        return ("emergency", (float(value["retry"]), float(value["expire"]), value["receipts"]))

    if value == "0":
        return ("normal", None)

    if value == "1":
        return ("high", None)

    if value == "-1":
        return ("low", None)

    if value == "-2":
        return ("lowest", None)

    raise ValueError(f"Invalid priority format: {value}")
