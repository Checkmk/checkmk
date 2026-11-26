#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from cmk.gui.watolib.notification_parameter import migrate_webhook_url_to_password
from cmk.rulesets.internal.form_specs import (
    InternalProxy,
    migrate_to_internal_proxy,
)
from cmk.rulesets.v1 import Help, Message, Title
from cmk.rulesets.v1.form_specs import (
    DictElement,
    Dictionary,
    FixedValue,
    Password,
)
from cmk.rulesets.v1.form_specs.validators import LengthInRange, MatchRegex

from ._helpers import (
    get_url_prefix_setting,
    validate_password_text,
)


def form_spec() -> Dictionary:
    return Dictionary(
        title=Title("Splunk On-Call parameters"),
        elements={
            "webhook_url": DictElement(
                required=True,
                parameter_form=Password(
                    title=Title("Splunk On-Call REST endpoint"),
                    help_text=Help(
                        "Learn how to set up a REST endpoint "
                        '<a href="https://help.victorops.com/knowledge-base/victorops-restendpoint-integration/" target="_blank">here</a>.'
                        "<br />This URL can also be collected from the password store of Checkmk."
                    ),
                    migrate=migrate_webhook_url_to_password,
                    custom_validate=[
                        LengthInRange(
                            min_value=1,
                            error_msg=Message("Please enter a valid REST endpoint"),
                        ),
                        validate_password_text(
                            MatchRegex(
                                regex=r"^https://alert\.victorops\.com/integrations/.+",
                                error_msg=Message(
                                    "The REST endpoint must begin with "
                                    "<tt>https://alert.victorops.com/integrations</tt>"
                                ),
                            )
                        ),
                    ],
                ),
            ),
            "ignore_ssl": DictElement(
                parameter_form=FixedValue(
                    value=True,
                    title=Title("Disable SSL certificate verification"),
                    help_text=Help("Ignore unverified HTTPS request warnings. Use with caution."),
                ),
            ),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(migrate=migrate_to_internal_proxy)
            ),
            "url_prefix": get_url_prefix_setting(),
        },
    )
