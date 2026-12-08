#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.user import UserId
from cmk.ccc.version import Edition
from cmk.gui.quick_setup.config_setups.aws_deprecated.form_specs import quick_setup_aws_form_spec
from cmk.gui.quick_setup.v0_unstable.definitions import (
    QSHostName,
    QSHostPath,
    QSSiteSelection,
    UniqueFormSpecIDStr,
)
from cmk.gui.quick_setup.v0_unstable.predefined import (
    collect_params_from_form_data,
    collect_params_with_defaults_from_form_data,
    collect_passwords_from_form_data,
)
from cmk.gui.quick_setup.v0_unstable.type_defs import ParsedFormData
from cmk.gui.quick_setup.v0_unstable.widgets import FormSpecId
from cmk.gui.session_context import UserContext
from cmk.gui.utils.roles import UserPermissions
from cmk.password_store.v1 import Secret
from cmk.rulesets.v1 import Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DictElement,
    Dictionary,
    Password,
)
from cmk.server_side_calls_backend import load_special_agents

ALL_FORM_SPEC_DATA: ParsedFormData = {
    FormSpecId(UniqueFormSpecIDStr): {
        "account_name": "my_aws_account",
    },
    FormSpecId("credentials"): {
        "access_key_id": "my_access_key",
        "secret_access_key": (
            "cmk_postprocessed",
            "explicit_password",
            ("ca2f6299-622f-4339-80bb-14a4ae03bdda", "my_secret_access_key"),
        ),
    },
    FormSpecId("host_data"): {
        QSHostName: "my_quick_setup_aws_host",
        QSHostPath: "a/path/to/my/quick_setup/aws/host",
    },
    FormSpecId("configure_host_and_region"): {
        "regions_to_monitor": {
            "input_context": {},
        },
    },
    FormSpecId("configure_services_to_monitor"): {
        "global_services": {},
        "services": {
            "ec2": ["all", {"limits": "limits"}],
            "ebs": ["all", {"limits": "limits"}],
            "s3": ["all", {"limits": "limits"}],
            "glacier": ["all", {"limits": "limits"}],
            "elb": ["all", {"limits": "limits"}],
            "elbv2": ["all", {"limits": "limits"}],
            "rds": ["all", {"limits": "limits"}],
            "cloudwatch_alarms": ["all", {"limits": "limits"}],
            "dynamodb": ["all", {"limits": "limits"}],
            "wafv2": ["all", {"limits": "limits"}],
            "aws_lambda": ["all", {"limits": "limits"}],
            "sns": ["all", {"limits": "limits"}],
            "ecs": ["all", {"limits": "limits"}],
            "elasticache": ["all", {"limits": "limits"}],
        },
    },
    FormSpecId("site"): {QSSiteSelection: "my_site"},
    FormSpecId("aws_other_options"): {"overall_tags": {}, "proxy_details": {}},
}

EXPECTED_PARAMS = {
    "access_key_id": "my_access_key",
    "secret_access_key": (
        "cmk_postprocessed",
        "explicit_password",
        ("ca2f6299-622f-4339-80bb-14a4ae03bdda", "my_secret_access_key"),
    ),
    "regions_to_monitor": {
        "input_context": {},
    },
    "proxy_details": {},
    "global_services": {},
    "services": {
        "ec2": ["all", {"limits": "limits"}],
        "ebs": ["all", {"limits": "limits"}],
        "s3": ["all", {"limits": "limits"}],
        "glacier": ["all", {"limits": "limits"}],
        "elb": ["all", {"limits": "limits"}],
        "elbv2": ["all", {"limits": "limits"}],
        "rds": ["all", {"limits": "limits"}],
        "cloudwatch_alarms": ["all", {"limits": "limits"}],
        "dynamodb": ["all", {"limits": "limits"}],
        "wafv2": ["all", {"limits": "limits"}],
        "aws_lambda": ["all", {"limits": "limits"}],
        "sns": ["all", {"limits": "limits"}],
        "ecs": ["all", {"limits": "limits"}],
        "elasticache": ["all", {"limits": "limits"}],
    },
    "overall_tags": {},
}

CRE_GLOBAL_SERVICES = {
    "ce": ("none", None),
}
ALL_GLOBAL_SERVICES = {
    **CRE_GLOBAL_SERVICES,
    "cloudfront": ("none", None),
    "route53": ("none", None),
}


def _expected_params_with_defaults(ed: Edition) -> dict[str, object]:
    return {
        **EXPECTED_PARAMS,
        "piggyback_naming_convention": "ip_region_instance",
        "access": {},
        "global_services": (
            CRE_GLOBAL_SERVICES if ed is Edition.COMMUNITY else ALL_GLOBAL_SERVICES
        ),
    }


EXPECTED_PASSWORDS = {"ca2f6299-622f-4339-80bb-14a4ae03bdda": Secret("my_secret_access_key")}


def test_quick_setup_collect_params_from_form_data() -> None:
    load_special_agents(raise_errors=True)  # why?
    assert (
        collect_params_from_form_data(ALL_FORM_SPEC_DATA, quick_setup_aws_form_spec())
        == EXPECTED_PARAMS
    )


def test_quick_setup_collect_passwords_from_form_data() -> None:
    load_special_agents(raise_errors=True)  # why?
    assert (
        collect_passwords_from_form_data(ALL_FORM_SPEC_DATA, quick_setup_aws_form_spec())
        == EXPECTED_PASSWORDS
    )


def test_quick_setup_collects_a_password_nested_in_a_cascading_choice() -> None:
    parameter_form = Dictionary(
        elements={
            "auth": DictElement(
                parameter_form=CascadingSingleChoice(
                    elements=[
                        CascadingSingleChoiceElement(
                            name="secret",
                            title=Title("Secret"),
                            parameter_form=Dictionary(
                                elements={"password": DictElement(parameter_form=Password())}
                            ),
                        ),
                    ],
                ),
            ),
        }
    )
    form_data: ParsedFormData = {
        FormSpecId("credentials"): {
            "auth": (
                "secret",
                {"password": ("cmk_postprocessed", "explicit_password", ("pw_id", "my_secret"))},
            )
        },
    }

    passwords = collect_passwords_from_form_data(form_data, parameter_form)

    assert passwords == {"pw_id": Secret("my_secret")}


@pytest.mark.skip("There currently is no quick setup rule with defaults we could test with.")
@pytest.mark.usefixtures("patch_theme")
def test_quick_setup_collect_params_with_defaults_from_form_data(
    with_user: tuple[UserId, str], test_edition: Edition
) -> None:
    load_special_agents(raise_errors=True)  # why?
    with UserContext(with_user[0], UserPermissions({}, {}, {}, [])):
        assert collect_params_with_defaults_from_form_data(
            ALL_FORM_SPEC_DATA, quick_setup_aws_form_spec()
        ) == _expected_params_with_defaults(test_edition)
