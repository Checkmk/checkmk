#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import re
import socket
from collections.abc import Iterator, Mapping, Sequence
from typing import cast

from cmk.automations.results import DiagSpecialAgentHostConfig, DiagSpecialAgentInput
from cmk.ccc.hostaddress import HostName
from cmk.checkengine.discovery import CheckPreviewEntry
from cmk.gui.form_specs import (
    get_visitor,
    RawFrontendData,
    serialize_data_for_frontend,
    VisitorOptions,
)
from cmk.gui.logged_in import user
from cmk.gui.quick_setup.private.widgets import ConditionalNotificationStageWidget
from cmk.gui.quick_setup.v0_unstable.setups import QuickSetupContext, QuickSetupStage
from cmk.gui.quick_setup.v0_unstable.type_defs import ParsedFormData, ServiceInterest
from cmk.gui.quick_setup.v0_unstable.widgets import (
    Collapsible,
    FormSpecId,
    FormSpecWrapper,
    ListOfWidgets,
    Widget,
)
from cmk.gui.watolib.passwords import load_passwords
from cmk.password_store.v1 import Secret
from cmk.rulesets.v1.form_specs import Dictionary, FormSpec
from cmk.utils.ip_lookup import IPStackConfig


def collect_params_with_defaults_from_form_data(
    all_stages_form_data: ParsedFormData, parameter_form: Dictionary
) -> Mapping[str, object]:
    default_dict = _get_rule_defaults(parameter_form)
    if not isinstance(default_dict, dict):
        raise TypeError("Rule defaults options are not a dictionary")
    return _add_defaults_to_form_data(
        default_dict,
        _collect_params_from_form_data(all_stages_form_data, parameter_form),
    )


def password_values_in_form_data(
    all_stages_form_data: ParsedFormData, parameter_form: Dictionary
) -> Iterator[tuple[str, str, str]]:
    """The passwords in the fields of the parameter form, as (password type, id, password).

    A password can be a field of its own or nested in a dictionary, a list or a cascading
    choice, for example the secret of an authentication choice.
    """
    for form_data in all_stages_form_data.values():
        if not isinstance(form_data, dict):
            continue
        for form_spec_id, form_spec_value in form_data.items():
            if form_spec_id in parameter_form.elements:
                yield from _password_values(form_spec_value)


def _password_values(value: object) -> Iterator[tuple[str, str, str]]:
    match value:
        case (
            "cmk_postprocessed",
            "explicit_password" | "stored_password" as kind,
            (str(pw_id), str(pw)),
        ):
            yield kind, pw_id, pw
        case dict():
            for element in value.values():
                yield from _password_values(element)
        case list() | tuple():
            for element in value:
                yield from _password_values(element)
        case _:
            pass


def collect_passwords_from_form_data(
    all_stages_form_data: ParsedFormData, parameter_form: Dictionary
) -> Mapping[str, Secret[str]]:
    return {
        pw_id: Secret(
            pw if kind == "explicit_password" else load_passwords(user)[pw_id]["password"]
        )
        for kind, pw_id, pw in password_values_in_form_data(all_stages_form_data, parameter_form)
    }


def create_diag_special_agent_input(
    rulespec_name: str,
    host_name: str | None,
    relay_id: str | None,
    passwords: Mapping[str, Secret[str]],
    params: Mapping[str, object],
) -> DiagSpecialAgentInput:
    return DiagSpecialAgentInput(
        host_config=DiagSpecialAgentHostConfig(
            host_name=HostName(host_name or ""),
            host_alias=host_name or "",
            relay_id=relay_id,
            ip_address=None,
            ip_stack_config=IPStackConfig.NO_IP,
            host_attrs={},
            macros={},
            host_primary_family=socket.AddressFamily.AF_INET,
            host_additional_addresses_ipv4=[],
            host_additional_addresses_ipv6=[],
        ),
        agent_name=rulespec_name.split(":")[1],
        params=params,
        passwords=passwords,
    )


def find_id_in_form_data(form_data: object, target_key: str) -> None | str:
    if isinstance(form_data, dict):
        for key, value in form_data.items():
            if key == target_key:
                assert isinstance(value, str)
                return value
            result = find_id_in_form_data(value, target_key)
            if result is not None:
                return result
        return None
    if isinstance(form_data, list):
        for item in form_data:
            result = find_id_in_form_data(item, target_key)
            if result is not None:
                return result
    return None


def _add_defaults_to_form_data(
    default_dict: dict, update_dict: Mapping[str, object]
) -> Mapping[str, object]:
    return {
        **{
            key: (
                _add_defaults_to_form_data(default_dict[key], value)
                if isinstance(value, dict)
                and key in default_dict
                and isinstance(default_dict[key], dict)
                else value
            )
            for key, value in update_dict.items()
        },
        **{key: value for key, value in default_dict.items() if key not in update_dict},
    }


def _collect_params_from_form_data(
    all_stages_form_data: ParsedFormData,
    parameter_form: Dictionary,
) -> Mapping[str, object]:
    possible_expected_keys = parameter_form.elements.keys()

    return {
        form_spec_id: form_spec_value
        for form_data in all_stages_form_data.values()
        if isinstance(form_data, dict)
        for form_spec_id, form_spec_value in form_data.items()
        if form_spec_id in possible_expected_keys
    }


def _get_rule_defaults(parameter_form: Dictionary) -> object:
    # We need to create a valid default ruleset configuration that adheres to the form spec.
    # This two-step process:
    # 1.  First serialize the form to the frontend format, which automatically fills in
    #     any missing values with appropriate defaults (including fallback values for invalid entries)
    # 1a. Invalid entries exist since we have required dictelements without a DefaultValue prefill
    # 2.  Then convert this valid structure back to disk format so it can be properly merged
    #     with the actual configuration data from the quick setup stages
    return get_visitor(
        parameter_form, VisitorOptions(migrate_values=True, mask_values=False)
    ).to_disk(
        RawFrontendData(
            serialize_data_for_frontend(
                form_spec=parameter_form,
                field_id="rule_id",
                do_validate=False,
            ).data,
        )
    )


def _match_service_interest(  # astrein: disable=unused-private-name
    check_preview_entry: CheckPreviewEntry, services_of_interest: Sequence[ServiceInterest]
) -> ServiceInterest | None:
    for service_of_interest in services_of_interest:
        # TODO: decide if we want to match on all of services_of_interest (and yield the service
        #  interests) or just the first one just like now.
        if re.match(
            service_of_interest.check_plugin_name_pattern, check_preview_entry.check_plugin_name
        ):
            return service_of_interest
    return None


def stage_components(stage: QuickSetupStage, ctx: QuickSetupContext) -> Sequence[Widget]:
    return (
        stage.configure_components(ctx)
        if callable(stage.configure_components)
        else stage.configure_components
    )


def _flatten_formspec_wrappers(components: Sequence[Widget]) -> Iterator[FormSpecWrapper]:
    for component in components:
        if isinstance(component, ListOfWidgets | Collapsible | ConditionalNotificationStageWidget):
            yield from iter(_flatten_formspec_wrappers(component.items))

        if isinstance(component, FormSpecWrapper):
            yield component


def build_formspec_map_from_stages(
    stages: Sequence[QuickSetupStage],
    ctx: QuickSetupContext,
) -> Mapping[FormSpecId, FormSpec]:
    return {
        widget.id: cast(FormSpec, widget.form_spec)
        for stage in stages
        for widget in _flatten_formspec_wrappers(stage_components(stage, ctx))
    }
