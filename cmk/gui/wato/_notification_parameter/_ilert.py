#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.watolib.notification_parameter import migrate_ilert_api_key_to_password
from cmk.rulesets.internal.form_specs import InternalProxy, migrate_to_internal_proxy
from cmk.rulesets.v1 import Help, Label, Title
from cmk.rulesets.v1.form_specs import (
    DefaultValue,
    DictElement,
    Dictionary,
    FieldSize,
    FixedValue,
    InputHint,
    Password,
    SingleChoice,
    SingleChoiceElement,
    String,
)

from ._helpers import get_url_prefix_setting


def form_spec() -> Dictionary:
    return Dictionary(
        # optional_keys=["ignore_ssl", "proxy_url"],
        title=Title("ilert parameters"),
        elements={
            "ilert_api_key": DictElement(
                parameter_form=Password(
                    title=Title("ilert alert source API key"),
                    help_text=Help("API key for ilert alert server"),
                    migrate=migrate_ilert_api_key_to_password,
                ),
                required=True,
            ),
            "ignore_ssl": DictElement(
                parameter_form=FixedValue(
                    value=True,
                    title=Title("Disable SSL certificate verification"),
                    label=Label("Disable SSL certificate verification"),
                    help_text=Help("Ignore unverified HTTPS request warnings. Use with caution."),
                ),
            ),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(
                    migrate=migrate_to_internal_proxy,
                ),
            ),
            "ilert_priority": DictElement(
                parameter_form=SingleChoice(
                    title=Title(
                        "Notification priority (this will override the priority configured in the alert source)"
                    ),
                    prefill=DefaultValue("HIGH"),
                    elements=[
                        SingleChoiceElement(
                            name="HIGH",
                            title=Title("High (with escalation)"),
                        ),
                        SingleChoiceElement(
                            name="LOW",
                            title=Title("Low (without escalation"),
                        ),
                    ],
                )
            ),
            "ilert_summary_host": DictElement(
                parameter_form=String(
                    title=Title("Custom incident summary for host alerts"),
                    prefill=InputHint(
                        "$NOTIFICATIONTYPE$ Host Alert: $HOSTNAME$ is $HOSTSTATE$ - $HOSTOUTPUT$"
                    ),
                    field_size=FieldSize.LARGE,
                )
            ),
            "ilert_summary_service": DictElement(
                parameter_form=String(
                    title=Title("Custom incident summary for service alerts"),
                    prefill=InputHint(
                        "$NOTIFICATIONTYPE$ Service Alert: "
                        "$HOSTALIAS$/$SERVICEDESC$ is $SERVICESTATE$ - "
                        "$SERVICEOUTPUT$"
                    ),
                    field_size=FieldSize.LARGE,
                )
            ),
            "url_prefix": get_url_prefix_setting(),
        },
    )
