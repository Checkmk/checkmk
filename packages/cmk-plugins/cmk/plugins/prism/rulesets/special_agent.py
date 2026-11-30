#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

from cmk.rulesets.v1 import Help, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    DefaultValue,
    DictElement,
    Dictionary,
    InputHint,
    Integer,
    migrate_to_password,
    Password,
    String,
    TimeMagnitude,
    TimeSpan,
)
from cmk.rulesets.v1.form_specs.validators import LengthInRange, NetworkPort
from cmk.rulesets.v1.rule_specs import SpecialAgent, Topic


def _migrate(values: object) -> dict[str, object]:
    assert isinstance(values, dict)
    values.setdefault("no_cert_check", False)
    values.pop("api_version", None)
    return values


def _form_spec(help_text: Help) -> Dictionary:
    return Dictionary(
        help_text=help_text,
        migrate=_migrate,
        elements={
            "port": DictElement(
                parameter_form=Integer(
                    title=Title("TCP port for connection"),
                    custom_validate=(NetworkPort(),),
                    prefill=DefaultValue(9440),
                ),
                required=False,
            ),
            "username": DictElement(
                parameter_form=String(title=Title("User ID for web login")),
                required=True,
            ),
            "password": DictElement(
                parameter_form=Password(
                    title=Title("Password of the user"),
                    custom_validate=(LengthInRange(min_value=1),),
                    migrate=migrate_to_password,
                ),
                required=True,
            ),
            "no_cert_check": DictElement(
                parameter_form=BooleanChoice(
                    title=Title("Skip TLS certificate verification"),
                    prefill=DefaultValue(False),
                ),
                required=True,
            ),
            "timeout": DictElement(
                parameter_form=TimeSpan(
                    title=Title("Connection timeout"),
                    displayed_magnitudes=(TimeMagnitude.SECOND,),
                    prefill=InputHint(10.0),
                ),
            ),
        },
    )


def _form_spec_legacy() -> Dictionary:
    return _form_spec(
        Help(
            "Monitors Nutanix through the legacy Prism v1/v2 APIs. "
            "Assign this rule to a Prism Element or a Prism Central host. "
            "Nutanix is deprecating these APIs: for Prism Central 7.3 or later managing "
            "clusters running AOS 7.3 or later, use the rule "
            '"Nutanix Prism (v4 API)" instead. '
            "Note: Simultaneous monitoring of both Nutanix Prism Element "
            "and Nutanix Prism Central is not supported. "
            "Doing so may cause conflicting piggyback data."
        )
    )


def _form_spec_v4() -> Dictionary:
    return _form_spec(
        Help(
            "Monitors Nutanix through the Prism Central v4 APIs. "
            "API v4 requires Prism Central 7.3 or later managing clusters "
            "running AOS 7.3 or later. Assign this rule to the Prism Central host. "
            "Prism Element is not supported: for Prism Element, or for older versions, "
            'use the rule "Nutanix Prism (v1/v2 API)". '
            "Do not assign both Nutanix Prism rules to the same host."
        )
    )


rule_spec_special_agent_prism = SpecialAgent(
    topic=Topic.OPERATING_SYSTEM,
    name="prism",
    title=Title("Nutanix Prism (v1/v2 API)"),
    parameter_form=_form_spec_legacy,
)

rule_spec_special_agent_prism_v4 = SpecialAgent(
    topic=Topic.OPERATING_SYSTEM,
    name="prism_v4",
    title=Title("Nutanix Prism (v4 API)"),
    parameter_form=_form_spec_v4,
)
