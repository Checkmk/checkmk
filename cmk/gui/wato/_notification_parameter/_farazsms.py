#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from cmk.rulesets.internal.form_specs import InternalProxy, migrate_to_internal_proxy
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    DictElement,
    Dictionary,
    FixedValue,
    migrate_to_password,
    Password,
    String,
    validators,
)

from ._helpers import get_url_prefix_setting


def form_spec() -> Dictionary:
    return Dictionary(
        title=Title("Faraz SMS Alerting parameters"),
        elements={
            "password": DictElement(
                required=True,
                parameter_form=Password(
                    title=Title("API key"),
                    custom_validate=(
                        validators.LengthInRange(
                            min_value=1,
                            error_msg=Message("API key cannot be empty"),
                        ),
                    ),
                    help_text=Help(
                        "The API key from your Faraz SMS account (https://farazsms.com). "
                        "Messages are sent to the pager number of the contact."
                    ),
                    migrate=migrate_to_password,
                ),
            ),
            "line_number": DictElement(
                required=True,
                parameter_form=String(
                    title=Title("Sender line"),
                    help_text=Help(
                        "The numeric Faraz SMS line used to send messages, for example 3000505."
                    ),
                    custom_validate=(
                        validators.LengthInRange(
                            min_value=1,
                            error_msg=Message("Sender line cannot be empty"),
                        ),
                    ),
                ),
            ),
            "url_prefix": get_url_prefix_setting(),
            "ignore_ssl": DictElement(
                parameter_form=FixedValue(
                    title=Title("Disable SSL certificate verification"),
                    label=Label("Disable SSL certificate verification"),
                    help_text=Help("Ignore unverified HTTPS request warnings. Use with caution."),
                    value=True,
                )
            ),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(
                    migrate=migrate_to_internal_proxy,
                )
            ),
        },
    )
