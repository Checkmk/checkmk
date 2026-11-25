#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import ipaddress
from collections import Counter
from collections.abc import Mapping, Sequence

from cmk.plugins.smb.lib.disk_smb_service_name import service_name, SHARE_MACRO
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    DictGroup,
    Dictionary,
    FixedValue,
    Integer,
    LevelDirection,
    LevelsType,
    List,
    migrate_to_float_simple_levels,
    migrate_to_password,
    Password,
    Percentage,
    SimpleLevels,
    SingleChoice,
    SingleChoiceElement,
    String,
    validators,
)
from cmk.rulesets.v1.rule_specs import ActiveCheck, Topic


def _validate_ip_address(value: str) -> None:
    if value.startswith("$") and value.endswith("$"):
        return
    try:
        ipaddress.ip_address(value)
    except ValueError:
        raise validators.ValidationError(Message("Neither a valid IP address nor a macro"))


def _migrate_host(param: object) -> tuple[str, str]:
    match param:  # type: ignore[exhaustive-match]
        case "use_parent_host":
            return ("use_parent_host", "")
        case "define_host", str(host):
            return ("define_host", host)
        case (str(_key), str(_host)):
            return (_key, _host)
    raise ValueError(param)


def _migrate_auth(params: object) -> tuple[str, object]:
    match params:  # type: ignore[exhaustive-match]
        case ("credentials", credentials):
            return ("credentials", credentials)
        case ("none", None):
            return ("none", None)
        case (user, password):
            return ("credentials", {"user": user, "password": password})
        case {"user": user, "password": password}:
            return ("credentials", {"user": user, "password": password})
    raise ValueError(params)


def _migrate_to_endpoints(params: object) -> Mapping[str, object]:
    match params:  # type: ignore[exhaustive-match]
        case {"endpoints": _, "standard_settings": _} if isinstance(params, Mapping):
            return params
        case {"share": share, **settings}:
            return {
                "endpoints": [
                    {
                        "service_name": {"prefix": "auto", "name": SHARE_MACRO},
                        "share": share,
                    }
                ],
                "standard_settings": settings,
            }
    raise ValueError(params)


def _endpoint_service_name(endpoint: Mapping[str, object]) -> str | None:
    match endpoint:  # type: ignore[exhaustive-match]
        case {"service_name": {"prefix": str(prefix), "name": str(name)}, "share": str(share)}:
            return service_name(prefix, name, share)
    return None


def _validate_unique_service_names(endpoints: Sequence[Mapping[str, object]]) -> None:
    names = Counter(
        name for endpoint in endpoints if (name := _endpoint_service_name(endpoint)) is not None
    )
    if duplicates := sorted(name for name, count in names.items() if count > 1):
        raise validators.ValidationError(
            Message("Each share must result in a unique service name. Duplicates: %(names)s")
            % {"names": ", ".join(duplicates)}
        )


def _valuespec_settings(is_standard: bool) -> Dictionary:
    return Dictionary(
        title=(
            Title("Standard settings for all shares")
            if is_standard
            else Title("Individual settings for this share")
        ),
        help_text=(
            Help(
                "Standard settings are used for all shares unless overwritten by the "
                "individual settings of a share."
            )
            if is_standard
            else Help(
                "Individual settings overwrite the standard settings for this share. Each "
                "option you select here replaces the corresponding standard option as a whole."
            )
        ),
        elements={
            "host": DictElement(
                required=is_standard,
                parameter_form=CascadingSingleChoice(
                    title=Title("NetBIOS name of the server"),
                    help_text=Help(
                        "Choose, whether you want to use the parent host information for the NetBIOS server name,"
                        " or if you want to specify one."
                    ),
                    migrate=_migrate_host,
                    prefill=DefaultValue("use_parent_host"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="use_parent_host",
                            title=Title("Use parent host information for the NetBIOS server name"),
                            parameter_form=FixedValue(value=""),
                        ),
                        CascadingSingleChoiceElement(
                            name="define_host",
                            title=Title("Define name of NetBIOS server"),
                            parameter_form=String(
                                custom_validate=(validators.LengthInRange(min_value=1),),
                                help_text=Help("You can specify the NetBIOS server name."),
                            ),
                        ),
                    ],
                ),
            ),
            "ip_address": DictElement(
                parameter_form=String(
                    title=Title("IP address"),
                    help_text=Help(
                        "IP address of SMB share host (only necessary if SMB share host is in another network)"
                    ),
                    custom_validate=(_validate_ip_address,),
                    macro_support=True,
                ),
            ),
            "port": DictElement(
                parameter_form=Integer(
                    title=Title("TCP port"),
                    help_text=Help("TCP port number to connect to. Usually either 139 or 445."),
                    prefill=DefaultValue(445),
                    custom_validate=(validators.NetworkPort(),),
                ),
            ),
            "workgroup": DictElement(
                parameter_form=String(
                    title=Title("Workgroup"),
                    help_text=Help("Workgroup or domain used (defaults to <tt>WORKGROUP</tt>)"),
                    custom_validate=(validators.LengthInRange(min_value=1),),
                ),
            ),
            "auth": DictElement(
                parameter_form=CascadingSingleChoice(
                    title=Title("Authorization"),
                    help_text=Help(
                        "Without authentication, the check connects as the user <tt>guest</tt> "
                        "with an empty password."
                    ),
                    migrate=_migrate_auth,
                    prefill=DefaultValue("credentials"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="credentials",
                            title=Title("Username and password"),
                            parameter_form=Dictionary(
                                elements={
                                    "user": DictElement(
                                        required=True,
                                        parameter_form=String(
                                            title=Title("Username"),
                                            custom_validate=(
                                                validators.LengthInRange(min_value=1),
                                            ),
                                        ),
                                    ),
                                    "password": DictElement(
                                        required=True,
                                        parameter_form=Password(
                                            help_text=Help(
                                                "For security reasons it is recommended to use the password store for setting the password."
                                            ),
                                            title=Title("Password"),
                                            migrate=migrate_to_password,
                                        ),
                                    ),
                                },
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="none",
                            title=Title("No authentication"),
                            parameter_form=FixedValue(value=None),
                        ),
                    ],
                ),
            ),
            "levels": DictElement(
                required=is_standard,
                parameter_form=SimpleLevels(
                    title=Title("Levels for used disk space"),
                    level_direction=LevelDirection.UPPER,
                    migrate=migrate_to_float_simple_levels,
                    form_spec_template=Percentage(),
                    prefill_fixed_levels=DefaultValue((85.0, 95.0)),
                    prefill_levels_type=DefaultValue(LevelsType.FIXED),
                ),
            ),
        },
    )


def _valuespec_endpoints() -> List[Mapping[str, object]]:
    return List(
        title=Title("SMB shares to monitor"),
        help_text=Help(
            "Each share will result in its own service. If not specified or explicitly "
            "overwritten below the share, all standard settings will be used. You need "
            "to specify at least one share to monitor."
        ),
        add_element_label=Label("Add new share"),
        remove_element_label=Label("Remove this share"),
        no_element_label=Label("Please add at least one share to monitor"),
        custom_validate=(
            validators.LengthInRange(min_value=1),
            _validate_unique_service_names,
        ),
        element_template=Dictionary(
            elements={
                "service_name": DictElement(
                    required=True,
                    parameter_form=Dictionary(
                        title=Title("Service name"),
                        elements={
                            "prefix": DictElement(
                                required=True,
                                group=DictGroup(),
                                parameter_form=SingleChoice(
                                    title=Title("Prefix"),
                                    help_text=Help(
                                        "The prefix is automatically attached to each service "
                                        "name to be able to organize it. The prefix is static "
                                        "and will be <tt>SMB Share</tt>. Alternatively, you may "
                                        "choose not to use the prefix option."
                                    ),
                                    elements=[
                                        SingleChoiceElement(
                                            name="auto",
                                            title=Title('Use "SMB Share" as service name prefix'),
                                        ),
                                        SingleChoiceElement(
                                            name="none",
                                            title=Title("Do not use a prefix"),
                                        ),
                                    ],
                                    prefill=DefaultValue("auto"),
                                ),
                            ),
                            "name": DictElement(
                                required=True,
                                group=DictGroup(),
                                parameter_form=String(
                                    title=Title("Name"),
                                    help_text=Help(
                                        "The name is the individual part of the used service "
                                        "name. By default, the macro <tt>%(macro)s</tt> inserts the "
                                        "name of the share, without any <tt>$</tt> characters. "
                                        "You may use further macros in this field. The most "
                                        "common ones are $HOSTNAME$, $HOSTALIAS$ or $HOSTADDRESS$."
                                    )
                                    % {"macro": SHARE_MACRO},
                                    custom_validate=(validators.LengthInRange(min_value=1),),
                                    prefill=DefaultValue(SHARE_MACRO),
                                ),
                            ),
                        },
                    ),
                ),
                "share": DictElement(
                    required=True,
                    parameter_form=String(
                        title=Title("SMB share"),
                        help_text=Help(
                            "Enter the plain name of the share only, e. g. <tt>iso</tt>, <b>not</b> "
                            "the full UNC like <tt>\\\\servername\\iso</tt>"
                        ),
                        custom_validate=(validators.LengthInRange(min_value=1),),
                    ),
                ),
                "individual_settings": DictElement(
                    parameter_form=_valuespec_settings(is_standard=False),
                ),
            },
        ),
    )


def _valuespec_active_checks_disk_smb() -> Dictionary:
    return Dictionary(
        help_text=Help(
            "This rule set helps you to configure the active check "
            "plug-in <tt>check_disk_smb</tt> that checks the access to "
            "file system shares that are exported via SMB/CIFS."
        ),
        migrate=_migrate_to_endpoints,
        elements={
            "endpoints": DictElement(parameter_form=_valuespec_endpoints(), required=True),
            "standard_settings": DictElement(
                parameter_form=_valuespec_settings(is_standard=True), required=True
            ),
        },
    )


rule_spec_active_check_disk_smb = ActiveCheck(
    name="disk_smb",
    title=Title("Check SMB share access"),
    topic=Topic.STORAGE,
    parameter_form=_valuespec_active_checks_disk_smb,
)
