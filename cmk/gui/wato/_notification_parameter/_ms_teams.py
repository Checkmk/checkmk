#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from cmk.gui.watolib.notification_parameter import migrate_webhook_url_to_password
from cmk.notification_plugins.ms_teams_constants import (
    ms_teams_tmpl_host_details,
    ms_teams_tmpl_host_summary,
    ms_teams_tmpl_host_title,
    ms_teams_tmpl_svc_details,
    ms_teams_tmpl_svc_summary,
    ms_teams_tmpl_svc_title,
)
from cmk.rulesets.internal.form_specs import (
    InternalProxy,
    migrate_to_internal_proxy,
)
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    DefaultValue,
    DictElement,
    Dictionary,
    FieldSize,
    FixedValue,
    MultilineText,
    Password,
    String,
)
from cmk.rulesets.v1.form_specs.validators import LengthInRange

from ._helpers import (
    get_url_prefix_setting,
    notification_macro_help_fs,
)


def form_spec() -> Dictionary:
    return Dictionary(
        title=Title("Microsoft Teams parameters"),
        elements={
            "webhook_url": DictElement(
                required=True,
                parameter_form=Password(
                    title=Title("Webhook URL"),
                    help_text=Help(
                        "Create a workflow 'Post to a channel when a "
                        "webhook request is received' for a channel in MS "
                        "Teams and use the generated webhook URL.<br><br>"
                        "This URL can also be collected from the "
                        "password store of Checkmk."
                    ),
                    migrate=migrate_webhook_url_to_password,
                    custom_validate=[
                        LengthInRange(
                            min_value=1,
                            error_msg=Message("Please enter a valid Webhook URL"),
                        )
                    ],
                ),
            ),
            "proxy_url": DictElement(
                parameter_form=InternalProxy(migrate=migrate_to_internal_proxy)
            ),
            "url_prefix": get_url_prefix_setting(),
            "host_title": DictElement(
                parameter_form=String(
                    title=Title("Title for host notifications"),
                    help_text=notification_macro_help_fs(),
                    prefill=DefaultValue(ms_teams_tmpl_host_title()),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "service_title": DictElement(
                parameter_form=String(
                    title=Title("Title for service notifications"),
                    help_text=notification_macro_help_fs(),
                    prefill=DefaultValue(ms_teams_tmpl_svc_title()),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "host_summary": DictElement(
                parameter_form=String(
                    title=Title("Summary for host notifications"),
                    help_text=notification_macro_help_fs(),
                    prefill=DefaultValue(ms_teams_tmpl_host_summary()),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "service_summary": DictElement(
                parameter_form=String(
                    title=Title("Summary for service notifications"),
                    help_text=notification_macro_help_fs(),
                    prefill=DefaultValue(ms_teams_tmpl_svc_summary()),
                    field_size=FieldSize.LARGE,
                ),
            ),
            "host_details": DictElement(
                parameter_form=MultilineText(
                    title=Title("Details for host notifications"),
                    help_text=notification_macro_help_fs(),
                    monospaced=True,
                    prefill=DefaultValue(ms_teams_tmpl_host_details()),
                ),
            ),
            "service_details": DictElement(
                parameter_form=MultilineText(
                    title=Title("Details for service notifications"),
                    help_text=notification_macro_help_fs(),
                    monospaced=True,
                    prefill=DefaultValue(ms_teams_tmpl_svc_details()),
                ),
            ),
            "affected_host_groups": DictElement(
                parameter_form=FixedValue(
                    value=True,
                    title=Title("Show affected host groups"),
                    label=Label("Show affected host groups"),
                    help_text=Help("Show affected host groups in the created message."),
                ),
            ),
        },
    )
