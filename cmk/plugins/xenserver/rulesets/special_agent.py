#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.rulesets.v1 import Help, Label, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    DefaultValue,
    DictElement,
    Dictionary,
    Password,
    String,
    validators,
)
from cmk.rulesets.v1.rule_specs import SpecialAgent, Topic


def _parameter_form() -> Dictionary:
    return Dictionary(
        title=Title("Citrix XenServer"),
        help_text=Help(
            "This rule selects the special agent for Citrix XenServer pools. It queries the "
            "XenAPI of the pool master and monitors the hosts of the pool."
        ),
        elements={
            "url": DictElement(
                required=True,
                parameter_form=String(
                    title=Title("Pool master URL"),
                    help_text=Help("For example https://xenserver.example.com"),
                    custom_validate=(
                        validators.Url(
                            protocols=[validators.UrlProtocol.HTTP, validators.UrlProtocol.HTTPS]
                        ),
                    ),
                ),
            ),
            "verify_cert": DictElement(
                required=True,
                parameter_form=BooleanChoice(
                    title=Title("SSL certificate verification"),
                    label=Label("Verify the certificate of the pool master"),
                    help_text=Help(
                        "Disable this only for self-signed certificates that you cannot "
                        "replace, because it allows man-in-the-middle attacks."
                    ),
                    prefill=DefaultValue(True),
                ),
            ),
            "username": DictElement(
                required=True,
                parameter_form=String(
                    title=Title("Username"),
                    help_text=Help("A XenAPI user with the read-only role is sufficient."),
                    custom_validate=(validators.LengthInRange(min_value=1),),
                ),
            ),
            "password": DictElement(
                required=True,
                parameter_form=Password(
                    title=Title("Password"),
                    custom_validate=(validators.LengthInRange(min_value=1),),
                ),
            ),
        },
    )


rule_spec_special_agent_xenserver = SpecialAgent(
    name="xenserver",
    title=Title("Citrix XenServer"),
    topic=Topic.VIRTUALIZATION,
    parameter_form=_parameter_form,
)
