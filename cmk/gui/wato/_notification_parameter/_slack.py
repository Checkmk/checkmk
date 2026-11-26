#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from cmk.gui.watolib.notification_parameter import migrate_webhook_url_to_password
from cmk.rulesets.internal.form_specs import (
    InternalProxy,
    migrate_to_internal_proxy,
)
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    DictElement,
    Dictionary,
    FixedValue,
    Password,
    validators,
)

from ._helpers import (
    get_url_prefix_setting,
    validate_password_text,
)


def form_spec() -> Dictionary:
    return Dictionary(
        title=Title("Slack or Mattermost parameters"),
        elements={
            "webhook_url": DictElement(
                required=True,
                parameter_form=Password(
                    title=Title("Webhook URL"),
                    help_text=Help(
                        "Webhook URL. Set up Slack Webhook "
                        '<a href="https://my.slack.com/services/new/incoming-webhook/" target="_blank">here</a>.'
                        "<br />For Mattermost follow the documentation "
                        '<a href="https://docs.mattermost.com/developer/webhooks-incoming.html" target="_blank">here</a>.'
                        "<br />This URL can also be collected from the password store of Checkmk."
                    ),
                    migrate=migrate_webhook_url_to_password,
                    custom_validate=[
                        validators.LengthInRange(
                            min_value=1,
                            error_msg=Message("Please enter a valid Webhook URL"),
                        ),
                        validate_password_text(
                            validators.Url(protocols=[validators.UrlProtocol.HTTPS])
                        ),
                    ],
                ),
            ),
            "ignore_ssl": DictElement(
                parameter_form=FixedValue(
                    title=Title("Disable SSL certificate verification"),
                    label=Label("Disable SSL certificate verification"),
                    help_text=Help("Ignore unverified HTTPS request warnings. Use with caution."),
                    value=True,
                )
            ),
            "url_prefix": get_url_prefix_setting(),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(
                    migrate=migrate_to_internal_proxy,
                )
            ),
        },
    )
