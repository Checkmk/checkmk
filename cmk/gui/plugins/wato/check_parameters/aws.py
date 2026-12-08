#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="type-arg"

from collections.abc import Iterable, Mapping
from typing import Any

from cmk.gui.form_specs.generators.age import Age
from cmk.gui.form_specs.generators.alternative_utils import enable_deprecated_alternative
from cmk.gui.form_specs.unstable.legacy_converter import (
    TransformDataForLegacyFormatOrRecomposeFunction,
    Tuple,
)
from cmk.gui.form_specs.unstable.legacy_converter.generators import TupleLevels
from cmk.gui.i18n import _
from cmk.gui.plugins.wato.check_parameters.interfaces import _parameter_valuespec_if
from cmk.gui.plugins.wato.utils import (
    CheckParameterRulespecWithoutItem,
    rulespec_registry,
    RulespecGroupCheckParametersApplications,
)
from cmk.plugins.aws_deprecated.constants import (  # astrein: disable=module-layers
    AWS_EC2_INST_FAMILIES,
    AWS_EC2_INST_TYPES,
    AWS_EC2_LIMITS_DEFAULT,
    AWS_EC2_LIMITS_SPECIAL,
)
from cmk.rulesets.internal.form_specs import (
    CascadingSingleChoiceElementExtended,
    CascadingSingleChoiceExtended,
    CascadingSingleChoiceLayout,
)
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DataSize,
    DefaultValue,
    DictElement,
    Dictionary,
    FixedValue,
    Float,
    FormSpec,
    IECMagnitude,
    Integer,
    LevelDirection,
    Levels,
    List,
    Percentage,
    PredictiveLevels,
    ServiceState,
    SIMagnitude,
    String,
    TimeMagnitude,
    TimeSpan,
    validators,
)
from cmk.rulesets.v1.rule_specs import CheckParameters, HostAndItemCondition, HostCondition, Topic


def _fs_s3_buckets() -> Mapping[str, DictElement]:
    return {
        "bucket_size_levels": DictElement(
            parameter_form=enable_deprecated_alternative(
                wrapped_form_spec=CascadingSingleChoice(
                    title=Title("Upper levels for the bucket size"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="alternative_levels",
                            title=Title("Set levels"),
                            parameter_form=TupleLevels(
                                title=Title("Set levels"),
                                elements=[
                                    DataSize(
                                        title=Title("Warning at"),
                                        displayed_magnitudes=(
                                            IECMagnitude.BYTE,
                                            IECMagnitude.KIBI,
                                            IECMagnitude.MEBI,
                                            IECMagnitude.GIBI,
                                            IECMagnitude.TEBI,
                                        ),
                                    ),
                                    DataSize(
                                        title=Title("Critical at"),
                                        displayed_magnitudes=(
                                            IECMagnitude.BYTE,
                                            IECMagnitude.KIBI,
                                            IECMagnitude.MEBI,
                                            IECMagnitude.GIBI,
                                            IECMagnitude.TEBI,
                                        ),
                                    ),
                                ],
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="alternative_no_levels",
                            title=Title("No levels"),
                            parameter_form=TupleLevels(
                                title=Title("No levels"),
                                elements=[
                                    FixedValue(value=None),
                                    FixedValue(value=None),
                                ],
                            ),
                        ),
                    ],
                )
            ),
        )
    }


def _fs_glacier_vaults() -> Mapping[str, DictElement]:
    return {
        "vault_size_levels": DictElement(
            parameter_form=enable_deprecated_alternative(
                wrapped_form_spec=CascadingSingleChoice(
                    title=Title("Upper levels for the vault size"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="alternative_levels",
                            title=Title("Set levels"),
                            parameter_form=TupleLevels(
                                title=Title("Set levels"),
                                elements=[
                                    DataSize(
                                        title=Title("Warning at"),
                                        displayed_magnitudes=(
                                            IECMagnitude.BYTE,
                                            IECMagnitude.KIBI,
                                            IECMagnitude.MEBI,
                                            IECMagnitude.GIBI,
                                            IECMagnitude.TEBI,
                                        ),
                                    ),
                                    DataSize(
                                        title=Title("Critical at"),
                                        displayed_magnitudes=(
                                            IECMagnitude.BYTE,
                                            IECMagnitude.KIBI,
                                            IECMagnitude.MEBI,
                                            IECMagnitude.GIBI,
                                            IECMagnitude.TEBI,
                                        ),
                                    ),
                                ],
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="alternative_no_levels",
                            title=Title("No levels"),
                            parameter_form=TupleLevels(
                                title=Title("No levels"),
                                elements=[
                                    FixedValue(value=None),
                                    FixedValue(value=None),
                                ],
                            ),
                        ),
                    ],
                )
            ),
        )
    }


def _fs_burst_balance() -> Mapping[str, DictElement]:
    return {
        "burst_balance_levels_lower": DictElement(
            parameter_form=enable_deprecated_alternative(
                wrapped_form_spec=CascadingSingleChoice(
                    title=Title("Lower levels for burst balance"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="alternative_levels",
                            title=Title("Set levels"),
                            parameter_form=TupleLevels(
                                title=Title("Set levels"),
                                elements=[
                                    Percentage(title=Title("Warning at or below")),
                                    Percentage(title=Title("Critical at or below")),
                                ],
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="alternative_no_levels",
                            title=Title("No levels"),
                            parameter_form=TupleLevels(
                                title=Title("No levels"),
                                elements=[
                                    FixedValue(value=None),
                                    FixedValue(value=None),
                                ],
                            ),
                        ),
                    ],
                )
            ),
        )
    }


def _fs_cpu_credits_balance() -> Mapping[str, DictElement]:
    return {
        "balance_levels_lower": DictElement(
            parameter_form=enable_deprecated_alternative(
                wrapped_form_spec=CascadingSingleChoice(
                    title=Title("Lower levels for CPU balance"),
                    elements=[
                        CascadingSingleChoiceElement(
                            name="alternative_levels",
                            title=Title("Set levels"),
                            parameter_form=TupleLevels(
                                title=Title("Set levels"),
                                elements=[
                                    Integer(title=Title("Warning at or below")),
                                    Integer(title=Title("Critical at or below")),
                                ],
                            ),
                        ),
                        CascadingSingleChoiceElement(
                            name="alternative_no_levels",
                            title=Title("No levels"),
                            parameter_form=TupleLevels(
                                title=Title("No levels"),
                                elements=[
                                    FixedValue(value=None),
                                    FixedValue(value=None),
                                ],
                            ),
                        ),
                    ],
                )
            )
        )
    }


_NO_TITLE_SUFFIXES: Mapping[str, Title] = {}


def _http_errors_levels_title(http_err_code: str, title_suffixes: Mapping[str, Title]) -> Title:
    title = Title(  # astrein: disable=localization
        f"Upper percentual levels for HTTP {http_err_code.upper()} errors"
    )
    if (suffix := title_suffixes.get(http_err_code)) is None:
        return title
    return title + suffix


def _fs_elements_http_errors(
    http_err_codes: Iterable[str],
    title_suffixes: Mapping[str, Title] = _NO_TITLE_SUFFIXES,
) -> Mapping[str, DictElement]:
    return {
        "levels_http_%s_perc" % http_err_code: DictElement(
            parameter_form=TupleLevels(
                title=_http_errors_levels_title(http_err_code, title_suffixes),
                help_text=Help(  # astrein: disable=localization
                    f"Specify levels for HTTP {http_err_code.upper()} errors in percent "
                    "which refer to the total number of requests."
                ),
                elements=[
                    Percentage(title=Title("Warning at")),
                    Percentage(title=Title("Critical at")),
                ],
            ),
        )
        for http_err_code in http_err_codes
    }


def _fs_latency() -> Mapping[str, DictElement]:
    return {
        "levels_latency": DictElement(
            parameter_form=TupleLevels(
                title=Title("Upper levels for latency"), elements=[Age(), Age()]
            ),
        )
    }


def _item_spec_aws_limits_generic() -> String:
    return String(
        title=Title("Region name"), help_text=Help("An AWS region name such as 'eu-central-1'")
    )


def _match_aws_limit_levels(value: object) -> int:
    return 1 if value == (None, None, None) else 0


def _match_aws_limit(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, int) and not isinstance(value, bool):
        return 1
    return -1


def fs_aws_limits(
    resource: Title,
    default_limit: int,
    fs_limit_cls: type[DataSize] | None = None,
    unit: str = "",
    title_default: Title = Title("Limit from AWS API"),
) -> TransformDataForLegacyFormatOrRecomposeFunction:
    fs_limit: Integer | DataSize
    if fs_limit_cls is None:
        fs_limit = Integer(
            title=resource,
            unit_symbol=unit,
            prefill=DefaultValue(default_limit),
            custom_validate=[
                validators.NumberInRange(
                    min_value=1, error_msg=Message("Integer field cannot be empty")
                )
            ],
        )
    else:
        fs_limit = fs_limit_cls(
            title=resource,
            prefill=DefaultValue(default_limit),
            displayed_magnitudes=(
                IECMagnitude.BYTE,
                IECMagnitude.KIBI,
                IECMagnitude.MEBI,
                IECMagnitude.GIBI,
                IECMagnitude.TEBI,
            ),
            custom_validate=[
                validators.NumberInRange(
                    min_value=1, error_msg=Message("Integer field cannot be empty")
                )
            ],
        )

    return enable_deprecated_alternative(
        match_function=_match_aws_limit_levels,
        wrapped_form_spec=CascadingSingleChoice(
            title=resource,
            elements=[
                CascadingSingleChoiceElement(
                    name="alternative_levels",
                    title=Title("Set levels"),
                    parameter_form=Tuple(
                        layout="vertical",
                        elements=[
                            enable_deprecated_alternative(
                                match_function=_match_aws_limit,
                                wrapped_form_spec=CascadingSingleChoiceExtended(
                                    layout=CascadingSingleChoiceLayout.horizontal,
                                    elements=[
                                        CascadingSingleChoiceElement(
                                            name="no_limit",
                                            title=title_default,
                                            parameter_form=FixedValue(
                                                value=None,
                                            ),
                                        ),
                                        CascadingSingleChoiceElement(
                                            title=resource,
                                            name="with_limit",
                                            parameter_form=fs_limit,
                                        ),
                                    ],
                                ),
                            ),
                            Percentage(title=Title("Warning at"), prefill=DefaultValue(80.0)),
                            Percentage(title=Title("Critical at"), prefill=DefaultValue(90.0)),
                        ],
                    ),
                ),
                CascadingSingleChoiceElement(
                    name="alternative_no_levels",
                    title=Title("No levels"),
                    parameter_form=Tuple(
                        title=Title("No levels"),
                        elements=[
                            FixedValue(value=None),
                            FixedValue(value=None),
                            FixedValue(value=None),
                        ],
                    ),
                ),
            ],
        ),
    )


# .
#   .--Glacier-------------------------------------------------------------.
#   |                    ____ _            _                               |
#   |                   / ___| | __ _  ___(_) ___ _ __                     |
#   |                  | |  _| |/ _` |/ __| |/ _ \ '__|                    |
#   |                  | |_| | | (_| | (__| |  __/ |                       |
#   |                   \____|_|\__,_|\___|_|\___|_|                       |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_glacier_vaults() -> Dictionary:
    return Dictionary(elements=_fs_glacier_vaults())


rule_spec_aws_glacier_vault_archives = CheckParameters(
    name="aws_glacier_vault_archives",
    title=Title("AWS/Glacier vault objects (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_vaults,
    condition=HostAndItemCondition(item_title=Title("Vault name")),
)


rule_spec_aws_v2_glacier_vault_archives = CheckParameters(
    name="aws_v2_glacier_vault_archives",
    title=Title("AWS v2/Glacier vault objects"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_vaults,
    condition=HostCondition(),
)


rule_spec_aws_glacier_vaults = CheckParameters(
    name="aws_glacier_vaults",
    title=Title("AWS/Glacier vaults (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_vaults,
    condition=HostCondition(),
)


rule_spec_aws_v2_glacier_vaults = CheckParameters(
    name="aws_v2_glacier_vaults",
    title=Title("AWS v2/Glacier vaults"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_vaults,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_glacier_limits() -> Dictionary:
    return Dictionary(
        elements={
            "number_of_vaults": DictElement(
                parameter_form=fs_aws_limits(Title("Vaults"), 1000),
            )
        }
    )


rule_spec_aws_glacier_limits = CheckParameters(
    name="aws_glacier_limits",
    title=Title("AWS/Glacier limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_glacier_limits = CheckParameters(
    name="aws_v2_glacier_limits",
    title=Title("AWS v2/Glacier limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_glacier_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

#   .--S3------------------------------------------------------------------.


def _parameter_form_spec_aws_s3_buckets() -> Dictionary:
    return Dictionary(elements=_fs_s3_buckets())


rule_spec_aws_s3_buckets_objects = CheckParameters(
    name="aws_s3_buckets_objects",
    title=Title("AWS/S3 bucket objects (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_buckets,
    condition=HostAndItemCondition(item_title=Title("Bucket name")),
)


rule_spec_aws_v2_s3_buckets_objects = CheckParameters(
    name="aws_v2_s3_buckets_objects",
    title=Title("AWS v2/S3 bucket objects"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_buckets,
    condition=HostCondition(),
)


rule_spec_aws_s3_buckets = CheckParameters(
    name="aws_s3_buckets",
    title=Title("AWS/S3 buckets (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_buckets,
    condition=HostCondition(),
)


rule_spec_aws_v2_s3_buckets = CheckParameters(
    name="aws_v2_s3_buckets",
    title=Title("AWS v2/S3 buckets"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_buckets,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_s3_requests() -> Dictionary:
    return Dictionary(
        elements={
            "get_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for GET requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "put_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for PUT requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "delete_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for DELETE requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "head_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for HEAD requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "post_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for POST requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "select_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for SELECT requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
            "list_requests_perc": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper percentual levels for LIST requests"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            ),
        }
    )


rule_spec_aws_s3_requests = CheckParameters(
    name="aws_s3_requests",
    title=Title("AWS/S3 bucket requests (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_requests,
    condition=HostAndItemCondition(item_title=Title("Bucket name")),
)


rule_spec_aws_v2_s3_requests = CheckParameters(
    name="aws_v2_s3_requests",
    title=Title("AWS v2/S3 bucket requests"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_requests,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_s3_latency() -> Dictionary:
    return Dictionary(
        title=Title("Levels on latency"),
        elements={
            "levels_seconds": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels on total request latency"),
                    elements=[
                        Float(title=Title("Warning at"), unit_symbol="ms"),
                        Float(title=Title("Critical at"), unit_symbol="ms"),
                    ],
                ),
            )
        },
    )


rule_spec_aws_s3_latency = CheckParameters(
    name="aws_s3_latency",
    title=Title("AWS/S3 latency (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_latency,
    condition=HostAndItemCondition(item_title=Title("Bucket name")),
)


rule_spec_aws_v2_s3_latency = CheckParameters(
    name="aws_v2_s3_latency",
    title=Title("AWS v2/S3 latency"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_latency,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_s3_limits() -> Dictionary:
    return Dictionary(
        elements={
            "buckets": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Buckets"), 100, title_default=Title("Default limit set by AWS")
                ),
            )
        }
    )


rule_spec_aws_s3_limits = CheckParameters(
    name="aws_s3_limits",
    title=Title("AWS/S3 limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_s3_limits = CheckParameters(
    name="aws_v2_s3_limits",
    title=Title("AWS v2/S3 limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


def _parameter_form_spec_aws_s3_http_errors() -> Dictionary:
    return Dictionary(
        title=Title("Upper levels for HTTP errors"),
        elements=_fs_elements_http_errors(["4xx", "5xx"]),
    )


rule_spec_aws_s3_http_errors = CheckParameters(
    name="aws_s3_http_errors",
    title=Title("AWS/S3 HTTP errors (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_http_errors,
    condition=HostAndItemCondition(item_title=Title("Bucket name")),
)


rule_spec_aws_v2_s3_http_errors = CheckParameters(
    name="aws_v2_s3_http_errors",
    title=Title("AWS v2/S3 HTTP errors"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_s3_http_errors,
    condition=HostCondition(),
)

# .
#   .--EC2-----------------------------------------------------------------.
#   |                          _____ ____ ____                             |
#   |                         | ____/ ___|___ \                            |
#   |                         |  _|| |     __) |                           |
#   |                         | |__| |___ / __/                            |
#   |                         |_____\____|_____|                           |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_ec2_cpu_credits() -> Dictionary:
    return Dictionary(elements=_fs_cpu_credits_balance())


rule_spec_aws_ec2_cpu_credits = CheckParameters(
    name="aws_ec2_cpu_credits",
    title=Title("AWS/EC2 CPU credits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ec2_cpu_credits,
    condition=HostCondition(),
)


rule_spec_aws_v2_ec2_cpu_credits = CheckParameters(
    name="aws_v2_ec2_cpu_credits",
    title=Title("AWS v2/EC2 CPU credits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ec2_cpu_credits,
    condition=HostCondition(),
)


def _vs_limits_inst_types() -> List:
    return List(
        element_template=CascadingSingleChoiceExtended(
            layout=CascadingSingleChoiceLayout.horizontal,
            elements=[
                CascadingSingleChoiceElementExtended(
                    name=inst_type,
                    title=Title(inst_type),  # astrein: disable=localization
                    parameter_form=fs_aws_limits(
                        Title("%(inst_type)s instances") % {"inst_type": inst_type},
                        AWS_EC2_LIMITS_SPECIAL.get(inst_type, AWS_EC2_LIMITS_DEFAULT)[0],
                    ),
                )
                for inst_type in AWS_EC2_INST_TYPES
            ],
        ),
        title=Title("Set limits and levels for running on-demand instances"),
    )


def _vs_limits_vcpu_families() -> List:
    return List(
        element_template=CascadingSingleChoiceExtended(
            layout=CascadingSingleChoiceLayout.horizontal,
            elements=[
                CascadingSingleChoiceElementExtended(
                    name="%s_vcpu" % inst_fam,
                    title=fam_name,
                    parameter_form=fs_aws_limits(
                        fam_name,
                        AWS_EC2_LIMITS_SPECIAL.get("%s_vcpu" % inst_fam, AWS_EC2_LIMITS_DEFAULT)[0],
                    ),
                )
                for inst_fam, fam_name in AWS_EC2_INST_FAMILIES.items()
            ],
        ),
        title=Title("Set limits and levels for running on-demand vCPUs on instance families"),
    )


def _parameter_form_spec_aws_ec2_limits() -> Dictionary:
    return Dictionary(
        elements={
            "vpc_elastic_ip_addresses": DictElement(
                parameter_form=fs_aws_limits(Title("VPC Elastic IP addresses"), 5)
            ),
            "elastic_ip_addresses": DictElement(
                parameter_form=fs_aws_limits(Title("Elastic IP addresses"), 5)
            ),
            "vpc_sec_group_rules": DictElement(
                parameter_form=fs_aws_limits(Title("Rules of VPC security group"), 120),
            ),
            "vpc_sec_groups": DictElement(
                parameter_form=fs_aws_limits(Title("VPC security groups"), 2500)
            ),
            "if_vpc_sec_group": DictElement(
                parameter_form=fs_aws_limits(
                    Title("VPC security groups of elastic network interface"), 5
                ),
            ),
            "spot_inst_requests": DictElement(
                parameter_form=fs_aws_limits(Title("Spot instance requests"), 20)
            ),
            "active_spot_fleet_requests": DictElement(
                # weblate-flags: read-only, vendor-name
                parameter_form=fs_aws_limits(Title("Active Spot Fleet Requests"), 1000),
            ),
            "spot_fleet_total_target_capacity": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Spot Fleet Requests Total Target Capacity"), 5000
                ),
            ),
            "running_ondemand_instances_total": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total running on-demand instances (deprecated by AWS)"), 20
                ),
            ),
            "running_ondemand_instances_vcpus": DictElement(
                parameter_form=_vs_limits_vcpu_families()
            ),
            "running_ondemand_instances": DictElement(parameter_form=_vs_limits_inst_types()),
            "unknown_instance_types_state": DictElement(
                parameter_form=ServiceState(
                    title=Title("State if running instance types are unknown to Checkmk"),
                    help_text=Help(
                        "Checkmk does not check limits on EC2 instance types that it does not "
                        "know about. By default in this case, it will emit a warning so that "
                        "you are aware that the limits of these instances are unmonitored. You "
                        "can select a different service state for this scenario here."
                    ),
                    prefill=DefaultValue(ServiceState.WARN),
                ),
            ),
        }
    )


rule_spec_aws_ec2_limits = CheckParameters(
    name="aws_ec2_limits",
    title=Title("AWS/EC2 limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ec2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_ec2_limits = CheckParameters(
    name="aws_v2_ec2_limits",
    title=Title("AWS v2/EC2 limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ec2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

# .
#   .--CE------------------------------------------------------------------.
#   |                              ____ _____                              |
#   |                             / ___| ____|                             |
#   |                            | |   |  _|                               |
#   |                            | |___| |___                              |
#   |                             \____|_____|                             |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_costs_and_usage() -> Dictionary:
    return Dictionary(
        elements={
            "levels_unblended": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels for unblended costs"),
                    elements=[
                        Integer(title=Title("Warning at USD per day")),
                        Integer(title=Title("Critical at USD per day")),
                    ],
                ),
            )
        }
    )


rule_spec_aws_costs_and_usage = CheckParameters(
    name="aws_costs_and_usage",
    title=Title("AWS/CE costs and usage (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_costs_and_usage,
    condition=HostAndItemCondition(item_title=Title("Service name")),
)


rule_spec_aws_v2_costs_and_usage = CheckParameters(
    name="aws_v2_costs_and_usage",
    title=Title("AWS v2/CE costs and usage"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_costs_and_usage,
    condition=HostAndItemCondition(item_title=Title("Service name")),
)


def _parameter_form_spec_aws_reservation_utilization() -> Dictionary:
    return Dictionary(
        elements={
            "levels_utilization_percent": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Lower levels for reservation utilization"),
                    elements=[
                        Percentage(title=Title("Warning at"), prefill=DefaultValue(95.0)),
                        Percentage(title=Title("Critical at"), prefill=DefaultValue(90.0)),
                    ],
                ),
            )
        }
    )


rule_spec_aws_reservation_utilization = CheckParameters(
    name="aws_reservation_utilization",
    title=Title("AWS/CE total reservation utilization (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_reservation_utilization,
    condition=HostCondition(),
)


rule_spec_aws_v2_reservation_utilization = CheckParameters(
    name="aws_v2_reservation_utilization",
    title=Title("AWS v2/CE total reservation utilization"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_reservation_utilization,
    condition=HostCondition(),
)

# .
#   .--ELB-----------------------------------------------------------------.
#   |                          _____ _     ____                            |
#   |                         | ____| |   | __ )                           |
#   |                         |  _| | |   |  _ \                           |
#   |                         | |___| |___| |_) |                          |
#   |                         |_____|_____|____/                           |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_elb_statistics() -> Dictionary:
    return Dictionary(
        elements={
            "levels_surge_queue_length": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels for surge queue length"),
                    elements=[
                        Integer(title=Title("Warning at"), prefill=DefaultValue(1024)),
                        Integer(title=Title("Critical at"), prefill=DefaultValue(1024)),
                    ],
                ),
            ),
            "levels_spillover": DictElement(
                parameter_form=TupleLevels(
                    title=Title(
                        "Upper levels for the number of requests that were rejected (spillover)"
                    ),
                    elements=[
                        Float(
                            title=Title("Warning at"), prefill=DefaultValue(0.001), unit_symbol="/s"
                        ),
                        Float(
                            title=Title("Critical at"),
                            prefill=DefaultValue(0.001),
                            unit_symbol="/s",
                        ),
                    ],
                ),
            ),
        }
    )


rule_spec_aws_elb_statistics = CheckParameters(
    name="aws_elb_statistics",
    title=Title("AWS/ELB statistics (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_statistics,
    condition=HostCondition(),
)


rule_spec_aws_v2_elb_statistics = CheckParameters(
    name="aws_v2_elb_statistics",
    title=Title("AWS v2/ELB statistics"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_statistics,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elb_latency() -> Dictionary:
    return Dictionary(elements=_fs_latency())


rule_spec_aws_elb_latency = CheckParameters(
    name="aws_elb_latency",
    title=Title("AWS/ELB latency (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_latency,
    condition=HostCondition(),
)


rule_spec_aws_v2_elb_latency = CheckParameters(
    name="aws_v2_elb_latency",
    title=Title("AWS v2/ELB latency"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_latency,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elb_http() -> Dictionary:
    return Dictionary(
        title=Title("Upper levels for HTTP errors"),
        elements={
            "levels_load_balancers": DictElement(
                parameter_form=Dictionary(
                    title=Title("Upper levels for Load Balancers"),
                    elements=_fs_elements_http_errors(
                        ["3xx", "4xx", "5xx", "500", "502", "503", "504"],
                        title_suffixes={
                            http_err_code: Title(" (application load balancers only)")
                            for http_err_code in ["3xx", "500", "502", "503", "504"]
                        },
                    ),
                ),
            ),
            "levels_backend_targets": DictElement(
                parameter_form=Dictionary(
                    title=Title("Upper levels for backend"),
                    elements=_fs_elements_http_errors(["2xx", "3xx", "4xx", "5xx"]),
                ),
            ),
        },
    )


rule_spec_aws_elb_http = CheckParameters(
    name="aws_elb_http",
    title=Title("AWS/ELB HTTP errors (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_http,
    condition=HostCondition(),
)


rule_spec_aws_v2_elb_http = CheckParameters(
    name="aws_v2_elb_http",
    title=Title("AWS v2/ELB HTTP errors"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_http,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elb_healthy_hosts() -> Dictionary:
    return Dictionary(
        elements={
            "levels_overall_hosts_health_perc": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper percentual levels for healthy hosts"),
                    help_text=Help(
                        "These levels refer to the total number of instances or hosts "
                        "that are registered to the load balancer which is the sum of "
                        "healthy and unhealthy instances."
                    ),
                    elements=[
                        Percentage(title=Title("Warning at")),
                        Percentage(title=Title("Critical at")),
                    ],
                ),
            )
        }
    )


rule_spec_aws_elb_healthy_hosts = CheckParameters(
    name="aws_elb_healthy_hosts",
    title=Title("AWS/ELB healthy hosts (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_healthy_hosts,
    condition=HostCondition(),
)


rule_spec_aws_v2_elb_healthy_hosts = CheckParameters(
    name="aws_v2_elb_healthy_hosts",
    title=Title("AWS v2/ELB healthy hosts"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_healthy_hosts,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elb_backend_connection_errors() -> Dictionary:
    return Dictionary(
        elements={
            "levels_backend_connections_errors_rate": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels for backend connection errors per second"),
                    elements=[
                        Float(title=Title("Warning at"), unit_symbol="/s"),
                        Float(title=Title("Critical at"), unit_symbol="/s"),
                    ],
                ),
            )
        }
    )


rule_spec_aws_elb_backend_connection_errors = CheckParameters(
    name="aws_elb_backend_connection_errors",
    title=Title("AWS/ELB backend connection errors (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_backend_connection_errors,
    condition=HostCondition(),
)


rule_spec_aws_v2_elb_backend_connection_errors = CheckParameters(
    name="aws_v2_elb_backend_connection_errors",
    title=Title("AWS v2/ELB backend connection errors"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_backend_connection_errors,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elb_limits() -> Dictionary:
    return Dictionary(
        elements={
            "load_balancers": DictElement(
                parameter_form=fs_aws_limits(Title("Load balancers"), 20),
            ),
            "load_balancer_listeners": DictElement(
                parameter_form=fs_aws_limits(Title("Listeners per load balancer"), 100),
            ),
            "load_balancer_registered_instances": DictElement(
                parameter_form=fs_aws_limits(Title("Registered instances per load balancer"), 1000),
            ),
        }
    )


rule_spec_aws_elb_limits = CheckParameters(
    name="aws_elb_limits",
    title=Title("AWS/ELB limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_elb_limits = CheckParameters(
    name="aws_v2_elb_limits",
    title=Title("AWS v2/ELB limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elb_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

# .
#   .--ELBv2---------------------------------------------------------------.
#   |                    _____ _     ____       ____                       |
#   |                   | ____| |   | __ )_   _|___ \                      |
#   |                   |  _| | |   |  _ \ \ / / __) |                     |
#   |                   | |___| |___| |_) \ V / / __/                      |
#   |                   |_____|_____|____/ \_/ |_____|                     |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_elbv2_limits() -> Dictionary:
    return Dictionary(
        elements={
            "application_load_balancers": DictElement(
                parameter_form=fs_aws_limits(Title("Application load balancers"), 20),
            ),
            "application_load_balancer_rules": DictElement(
                parameter_form=fs_aws_limits(Title("Application load balancer rules"), 100),
            ),
            "application_load_balancer_listeners": DictElement(
                parameter_form=fs_aws_limits(Title("Application load balancer listeners"), 50),
            ),
            "application_load_balancer_target_groups": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Application load balancer target groups"), 3000
                ),
            ),
            "application_load_balancer_certificates": DictElement(
                parameter_form=fs_aws_limits(Title("Application load balancer certificates"), 25),
            ),
            "network_load_balancers": DictElement(
                parameter_form=fs_aws_limits(Title("Network Load balancers"), 20)
            ),
            "network_load_balancer_listeners": DictElement(
                parameter_form=fs_aws_limits(Title("Network Load Balancer Listeners"), 50),
            ),
            "network_load_balancer_target_groups": DictElement(
                parameter_form=fs_aws_limits(Title("Network Load Balancer Target Groups"), 3000),
            ),
            "load_balancer_target_groups": DictElement(
                parameter_form=fs_aws_limits(Title("Load balancers target groups"), 3000),
            ),
        }
    )


rule_spec_aws_elbv2_limits = CheckParameters(
    name="aws_elbv2_limits",
    title=Title("AWS/ELBv2 Limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_elbv2_limits = CheckParameters(
    name="aws_v2_elbv2_limits",
    title=Title("AWS v2/ELBv2 Limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


def _parameter_form_spec_aws_elbv2_lcu() -> Dictionary:
    return Dictionary(
        elements={
            "levels": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels for load balancer capacity units"),
                    elements=[Float(title=Title("Warning at")), Float(title=Title("Critical at"))],
                ),
            )
        }
    )


rule_spec_aws_elbv2_lcu = CheckParameters(
    name="aws_elbv2_lcu",
    title=Title("AWS/ELBv2 LCU (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_lcu,
    condition=HostCondition(),
)


rule_spec_aws_v2_elbv2_lcu = CheckParameters(
    name="aws_v2_elbv2_lcu",
    title=Title("AWS v2/ELBv2 LCU"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_lcu,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_elbv2_application_target_errors() -> Dictionary:
    return Dictionary(
        title=Title("Upper levels for HTTP & Lambda user errors"),
        elements={
            "levels_http": DictElement(
                parameter_form=Dictionary(
                    title=Title("Upper levels for HTTP errors"),
                    elements=_fs_elements_http_errors(["2xx", "3xx", "4xx", "5xx"]),
                ),
            ),
            "levels_lambda": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper percentual levels for Lambda user errors"),
                    help_text=Help(
                        "Specify levels for Lambda user errors in percent "
                        "which refer to the total number of requests."
                    ),
                    elements=[
                        Percentage(title=Title("Warning at")),
                        Percentage(title=Title("Critical at")),
                    ],
                ),
            ),
        },
    )


rule_spec_aws_elbv2_target_errors = CheckParameters(
    name="aws_elbv2_target_errors",
    title=Title("AWS/ELB application target errors (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_application_target_errors,
    condition=HostAndItemCondition(item_title=Title("Target group name")),
)


rule_spec_aws_v2_elbv2_target_errors = CheckParameters(
    name="aws_v2_elbv2_target_errors",
    title=Title("AWS v2/ELB application target errors"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_elbv2_application_target_errors,
    condition=HostAndItemCondition(item_title=Title("Target group name")),
)

# .
#   .--EBS-----------------------------------------------------------------.
#   |                          _____ ____ ____                             |
#   |                         | ____| __ ) ___|                            |
#   |                         |  _| |  _ \___ \                            |
#   |                         | |___| |_) |__) |                           |
#   |                         |_____|____/____/                            |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_burst_balance() -> Dictionary:
    return Dictionary(elements=_fs_burst_balance())


rule_spec_aws_ebs_burst_balance = CheckParameters(
    name="aws_ebs_burst_balance",
    title=Title("AWS/EBS burst balance (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_burst_balance,
    condition=HostAndItemCondition(item_title=Title("Block storage name")),
)


rule_spec_aws_v2_ebs_burst_balance = CheckParameters(
    name="aws_v2_ebs_burst_balance",
    title=Title("AWS v2/EBS burst balance"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_burst_balance,
    condition=HostAndItemCondition(item_title=Title("Block storage name")),
)


def _parameter_form_spec_aws_ebs_limits() -> Dictionary:
    return Dictionary(
        elements={
            "block_store_snapshots": DictElement(
                parameter_form=fs_aws_limits(Title("Total Block store snapshots"), 100000),
            ),
            "block_store_space_standard": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total Magnetic volumes space"), 300 * 1024**4, fs_limit_cls=DataSize
                ),
            ),
            "block_store_space_io1": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total Provisioned IOPS SSD (io1) space"),
                    300 * 1024**4,
                    fs_limit_cls=DataSize,
                ),
            ),
            "block_store_iops_io1": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total provisioned IOPS SSD (io1) I/O operations per seconds"), 300000
                ),
            ),
            "block_store_space_io2": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total Provisioned IOPS SSD (io2) space"),
                    20 * 1024**4,
                    fs_limit_cls=DataSize,
                ),
            ),
            "block_store_iops_io2": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total provisioned IOPS SSD (io2) I/O operations per seconds"), 100000
                ),
            ),
            "block_store_space_gp2": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total General Purpose SSD (gp2) space"),
                    300 * 1024**4,
                    fs_limit_cls=DataSize,
                ),
            ),
            "block_store_space_gp3": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total General Purpose SSD (gp3) space"),
                    300 * 1024**4,
                    fs_limit_cls=DataSize,
                ),
            ),
            "block_store_space_sc1": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total Cold HDD space"), 300 * 1024**4, fs_limit_cls=DataSize
                ),
            ),
            "block_store_space_st1": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Total Throughput Optimized HDD space"),
                    300 * 1024**4,
                    fs_limit_cls=DataSize,
                ),
            ),
        }
    )


rule_spec_aws_ebs_limits = CheckParameters(
    name="aws_ebs_limits",
    title=Title("AWS/EBS limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ebs_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_ebs_limits = CheckParameters(
    name="aws_v2_ebs_limits",
    title=Title("AWS v2/EBS limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_ebs_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

# .
#   .--RDS-----------------------------------------------------------------.
#   |                          ____  ____  ____                            |
#   |                         |  _ \|  _ \/ ___|                           |
#   |                         | |_) | | | \___ \                           |
#   |                         |  _ <| |_| |___) |                          |
#   |                         |_| \_\____/|____/                           |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _item_spec_aws_rds() -> String:
    return String(
        title=Title("Instance identifier & region"),
        help_text=Help(
            "Identifier of the DB instance and the name of the region in square brackets, e.g. "
            "'db-instance-1 \\[eu-central-1\\]'."
        ),
    )


rule_spec_aws_rds_cpu_credits = CheckParameters(
    name="aws_rds_cpu_credits",
    title=Title("AWS/RDS CPU credits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=lambda: Dictionary(
        elements={**_fs_cpu_credits_balance(), **_fs_burst_balance()}
    ),
    condition=HostAndItemCondition(
        item_title=Title("Instance identifier & region"), item_form=_item_spec_aws_rds()
    ),
)


rule_spec_aws_v2_rds_cpu_credits = CheckParameters(
    name="aws_v2_rds_cpu_credits",
    title=Title("AWS v2/RDS CPU credits"),
    topic=Topic.APPLICATIONS,
    parameter_form=lambda: Dictionary(
        elements={**_fs_cpu_credits_balance(), **_fs_burst_balance()}
    ),
    condition=HostCondition(),
)


def _parameter_form_spec_aws_rds_disk_usage() -> Dictionary:
    return Dictionary(
        elements={
            "levels": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper levels for disk usage"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Percentage(title=Title("Warning at")),
                                        Percentage(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            )
        }
    )


rule_spec_aws_rds_disk_usage = CheckParameters(
    name="aws_rds_disk_usage",
    title=Title("AWS/RDS disk usage (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_disk_usage,
    condition=HostAndItemCondition(
        item_title=Title("Instance identifier & region"), item_form=_item_spec_aws_rds()
    ),
)


rule_spec_aws_v2_rds_disk_usage = CheckParameters(
    name="aws_v2_rds_disk_usage",
    title=Title("AWS v2/RDS disk usage"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_disk_usage,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_rds_connections() -> Dictionary:
    return Dictionary(
        elements={
            "levels": DictElement(
                parameter_form=enable_deprecated_alternative(
                    wrapped_form_spec=CascadingSingleChoice(
                        title=Title("Upper levels for connections in use"),
                        elements=[
                            CascadingSingleChoiceElement(
                                name="alternative_levels",
                                title=Title("Set levels"),
                                parameter_form=TupleLevels(
                                    title=Title("Set levels"),
                                    elements=[
                                        Integer(title=Title("Warning at")),
                                        Integer(title=Title("Critical at")),
                                    ],
                                ),
                            ),
                            CascadingSingleChoiceElement(
                                name="alternative_no_levels",
                                title=Title("No levels"),
                                parameter_form=TupleLevels(
                                    title=Title("No levels"),
                                    elements=[
                                        FixedValue(value=None),
                                        FixedValue(value=None),
                                    ],
                                ),
                            ),
                        ],
                    )
                ),
            )
        }
    )


rule_spec_aws_rds_connections = CheckParameters(
    name="aws_rds_connections",
    title=Title("AWS/RDS connections (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_connections,
    condition=HostAndItemCondition(
        item_title=Title("Instance identifier & region"), item_form=_item_spec_aws_rds()
    ),
)


rule_spec_aws_v2_rds_connections = CheckParameters(
    name="aws_v2_rds_connections",
    title=Title("AWS v2/RDS connections"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_connections,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_rds_replica_lag() -> Dictionary:
    return Dictionary(
        elements={
            "lag_levels": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels on the replica lag"),
                    elements=[
                        Float(title=Title("Warning at"), unit_symbol="s"),
                        Float(title=Title("Critical at"), unit_symbol="s"),
                    ],
                ),
            ),
            "slot_levels": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels on the oldest replication slot lag"),
                    elements=[
                        DataSize(
                            title=Title("Warning at"),
                            displayed_magnitudes=(
                                IECMagnitude.BYTE,
                                IECMagnitude.KIBI,
                                IECMagnitude.MEBI,
                                IECMagnitude.GIBI,
                                IECMagnitude.TEBI,
                            ),
                        ),
                        DataSize(
                            title=Title("Critical at"),
                            displayed_magnitudes=(
                                IECMagnitude.BYTE,
                                IECMagnitude.KIBI,
                                IECMagnitude.MEBI,
                                IECMagnitude.GIBI,
                                IECMagnitude.TEBI,
                            ),
                        ),
                    ],
                ),
            ),
        }
    )


rule_spec_aws_rds_replica_lag = CheckParameters(
    name="aws_rds_replica_lag",
    title=Title("AWS/RDS replica lag (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_replica_lag,
    condition=HostAndItemCondition(
        item_title=Title("Instance identifier & region"), item_form=_item_spec_aws_rds()
    ),
)


rule_spec_aws_v2_rds_replica_lag = CheckParameters(
    name="aws_v2_rds_replica_lag",
    title=Title("AWS v2/RDS replica lag"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_replica_lag,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_v2_rds_cpu_utilization() -> Dictionary:
    return Dictionary(
        help_text=Help(
            "The CPU utilization sums up the percentages of CPU time that is used "
            "for user processes and kernel routines over all available cores within "
            "the last check interval. The possible range is from 0% to 100%"
        ),
        elements={
            "levels": DictElement(
                parameter_form=TupleLevels(
                    title=Title("Alert on too high CPU utilization"),
                    elements=[
                        Percentage(
                            title=Title("Warning at a utilization of"),
                            prefill=DefaultValue(80.0),
                        ),
                        Percentage(
                            title=Title("Critical at a utilization of"),
                            prefill=DefaultValue(90.0),
                        ),
                    ],
                ),
            ),
            "average": DictElement(
                parameter_form=Integer(
                    title=Title("Averaging"),
                    help_text=Help(
                        "Average the CPU utilization over the specified time period before "
                        "levels are applied."
                    ),
                    label=Label("Compute average over last "),
                    unit_symbol="minutes",
                    prefill=DefaultValue(15),
                    custom_validate=(validators.NumberInRange(min_value=1),),
                ),
            ),
        },
    )


rule_spec_aws_v2_rds_cpu_utilization = CheckParameters(
    name="aws_v2_rds_cpu_utilization",
    title=Title("AWS v2/RDS CPU utilization"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_v2_rds_cpu_utilization,
    condition=HostCondition(),
)


_MB = 1000**2


def _parameter_form_spec_aws_v2_rds_disk_io() -> Dictionary:
    # The elements of the rule "Disk I/O levels" for the metrics that RDS reports.
    return Dictionary(
        elements={
            "read_throughput": DictElement(
                parameter_form=Levels(
                    title=Title("Read throughput"),
                    form_spec_template=DataSize(
                        label=Label("/sec"), displayed_magnitudes=[SIMagnitude.MEGA]
                    ),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((50 * _MB, 100 * _MB)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_read_throughput",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
            "write_throughput": DictElement(
                parameter_form=Levels(
                    title=Title("Write throughput"),
                    form_spec_template=DataSize(
                        label=Label("/sec"), displayed_magnitudes=[SIMagnitude.MEGA]
                    ),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((50 * _MB, 100 * _MB)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_write_throughput",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
            "read_latency": DictElement(
                parameter_form=Levels(
                    title=Title("Disk read latency"),
                    form_spec_template=TimeSpan(displayed_magnitudes=[TimeMagnitude.MILLISECOND]),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((0.08, 0.16)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_read_latency",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
            "write_latency": DictElement(
                parameter_form=Levels(
                    title=Title("Disk write latency"),
                    form_spec_template=TimeSpan(displayed_magnitudes=[TimeMagnitude.MILLISECOND]),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((0.08, 0.16)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_write_latency",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
            "average": DictElement(
                parameter_form=TimeSpan(
                    title=Title("Averaging"),
                    displayed_magnitudes=[
                        TimeMagnitude.DAY,
                        TimeMagnitude.HOUR,
                        TimeMagnitude.MINUTE,
                        TimeMagnitude.SECOND,
                    ],
                    help_text=Help(
                        "When averaging is set, then all of the disk's metrics are averaged "
                        "over the selected interval - rather then the check interval. This allows "
                        "you to make your monitoring less reactive to short peaks. But it will also "
                        "introduce a loss of accuracy in your graphs. "
                    ),
                    prefill=DefaultValue(300.0),
                ),
            ),
            "read_ios": DictElement(
                parameter_form=Levels(
                    title=Title("Read operations"),
                    form_spec_template=Float(unit_symbol="1/s"),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((400.0, 600.0)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_read_ios",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
            "write_ios": DictElement(
                parameter_form=Levels(
                    title=Title("Write operations"),
                    form_spec_template=Float(unit_symbol="1/s"),
                    level_direction=LevelDirection.UPPER,
                    prefill_fixed_levels=DefaultValue((300.0, 400.0)),
                    predictive=PredictiveLevels(
                        reference_metric="disk_write_ios",
                        prefill_abs_diff=DefaultValue((0.0, 0.0)),
                    ),
                ),
            ),
        },
    )


rule_spec_aws_v2_rds_disk_io = CheckParameters(
    name="aws_v2_rds_disk_io",
    title=Title("AWS v2/RDS disk IO"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_v2_rds_disk_io,
    condition=HostCondition(),
)


rulespec_registry.register(
    CheckParameterRulespecWithoutItem(
        check_group_name="aws_v2_rds_network_io",
        group=RulespecGroupCheckParametersApplications,
        match_type="dict",
        parameter_valuespec=_parameter_valuespec_if,
        title=lambda: _("AWS v2/RDS network IO"),
    )
)


def _parameter_form_spec_aws_rds_limits() -> Dictionary:
    return Dictionary(
        elements={
            "db_instances": DictElement(
                parameter_form=fs_aws_limits(Title("DB instances"), 40),
            ),
            "reserved_db_instances": DictElement(
                parameter_form=fs_aws_limits(Title("Reserved DB instances"), 40)
            ),
            "allocated_storage": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Allocated storage"), 100 * 1024**4, fs_limit_cls=DataSize
                ),
            ),
            "db_security_groups": DictElement(
                parameter_form=fs_aws_limits(Title("DB security groups"), 25)
            ),
            "auths_per_db_security_groups": DictElement(
                parameter_form=fs_aws_limits(Title("Authorizations per DB security group"), 20),
            ),
            "db_parameter_groups": DictElement(
                parameter_form=fs_aws_limits(Title("DB parameter groups"), 50)
            ),
            "manual_snapshots": DictElement(
                parameter_form=fs_aws_limits(Title("Manual snapshots"), 100),
            ),
            "event_subscriptions": DictElement(
                parameter_form=fs_aws_limits(Title("Event subscriptions"), 20)
            ),
            "db_subnet_groups": DictElement(
                parameter_form=fs_aws_limits(Title("DB subnet groups"), 50),
            ),
            "option_groups": DictElement(
                parameter_form=fs_aws_limits(Title("Option groups"), 20),
            ),
            "subnet_per_db_subnet_groups": DictElement(
                parameter_form=fs_aws_limits(Title("Subnet per DB subnet groups"), 20),
            ),
            "read_replica_per_master": DictElement(
                # weblate-flags: read-only, domain-specific
                parameter_form=fs_aws_limits(Title("Read replica per master"), 5)
            ),
            "db_clusters": DictElement(
                parameter_form=fs_aws_limits(Title("DB clusters"), 40),
            ),
            "db_cluster_parameter_groups": DictElement(
                parameter_form=fs_aws_limits(Title("DB cluster parameter groups"), 50),
            ),
            "db_cluster_roles": DictElement(
                parameter_form=fs_aws_limits(Title("DB cluster roles"), 5),
            ),
        }
    )


rule_spec_aws_rds_limits = CheckParameters(
    name="aws_rds_limits",
    title=Title("AWS/RDS limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_rds_limits = CheckParameters(
    name="aws_v2_rds_limits",
    title=Title("AWS v2/RDS limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_rds_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

# .
#   .--Cloudwatch----------------------------------------------------------.
#   |         ____ _                 _               _       _             |
#   |        / ___| | ___  _   _  __| |_      ____ _| |_ ___| |__          |
#   |       | |   | |/ _ \| | | |/ _` \ \ /\ / / _` | __/ __| '_ \         |
#   |       | |___| | (_) | |_| | (_| |\ V  V / (_| | || (__| | | |        |
#   |        \____|_|\___/ \__,_|\__,_| \_/\_/ \__,_|\__\___|_| |_|        |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _parameter_form_spec_aws_cloudwatch_alarms_limits() -> Dictionary:
    return Dictionary(
        elements={
            "cloudwatch_alarms": DictElement(
                parameter_form=fs_aws_limits(Title("CloudWatch alarms"), 5000)
            )
        }
    )


rule_spec_aws_cloudwatch_alarms_limits = CheckParameters(
    name="aws_cloudwatch_alarms_limits",
    title=Title("AWS/CloudWatch alarms limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_cloudwatch_alarms_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)


rule_spec_aws_v2_cloudwatch_alarms_limits = CheckParameters(
    name="aws_v2_cloudwatch_alarms_limits",
    title=Title("AWS v2/CloudWatch alarms limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_cloudwatch_alarms_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_limits_generic()
    ),
)

# .
#   .--DynamoDB------------------------------------------------------------.
#   |         ____                                    ____  ____           |
#   |        |  _ \ _   _ _ __   __ _ _ __ ___   ___ |  _ \| __ )          |
#   |        | | | | | | | '_ \ / _` | '_ ` _ \ / _ \| | | |  _ \          |
#   |        | |_| | |_| | | | | (_| | | | | | | (_) | |_| | |_) |         |
#   |        |____/ \__, |_| |_|\__,_|_| |_| |_|\___/|____/|____/          |
#   |               |___/                                                  |
#   '----------------------------------------------------------------------'


def _fs_aws_dynamodb_capacity(title: Title, unit: str) -> Dictionary:
    elements_extr: list[FormSpec[Any]] = [
        Float(title=Title("Warning at"), unit_symbol=unit),
        Float(title=Title("Critical at"), unit_symbol=unit),
    ]

    # mypy is unhappy without splitting into elements_avg and elements_single_minmmax
    elements_avg: Mapping[str, DictElement] = {
        "levels_average": DictElement(
            parameter_form=Dictionary(
                title=Title("Levels on average usage"),
                elements={
                    "limit": DictElement(
                        parameter_form=Integer(
                            title=Title("Limit at (otherwise from AWS API for provisioned tables)"),
                            unit_symbol=unit,
                            prefill=DefaultValue(1),
                            help_text=Help(
                                "Specify the limit value against which the average consumption is "
                                "compared to compute the average usage. If not set, the limit "
                                "will be fetched from the AWS API. However, this is not possible "
                                "for on-demand tables. Therefore, no average usage can be "
                                "computed for these tables if this value is not specified."
                            ),
                            custom_validate=[
                                validators.NumberInRange(
                                    min_value=1, error_msg=Message("Integer field cannot be empty")
                                )
                            ],
                        ),
                    ),
                    "levels_upper": DictElement(
                        parameter_form=TupleLevels(
                            title=Title("Upper levels in percentage of limit"),
                            elements=[
                                Percentage(title=Title("Warning at"), prefill=DefaultValue(80)),
                                Percentage(title=Title("Critical at"), prefill=DefaultValue(90)),
                            ],
                        ),
                    ),
                    "levels_lower": DictElement(
                        parameter_form=TupleLevels(
                            title=Title("Lower levels in percentage of limit"),
                            elements=[
                                Percentage(title=Title("Warning at")),
                                Percentage(title=Title("Critical at")),
                            ],
                        ),
                    ),
                },
            )
        )
    }

    elements_single_minmmax: Mapping[str, DictElement] = {
        "levels_%s" % extr: DictElement(
            parameter_form=Dictionary(
                title=Title("Levels on %(extr)s single-request consumption") % {"extr": extr},
                elements={
                    "levels_upper": DictElement(
                        parameter_form=Tuple(title=Title("Upper levels"), elements=elements_extr),
                    ),
                    "levels_lower": DictElement(
                        parameter_form=Tuple(title=Title("Lower levels"), elements=elements_extr),
                    ),
                },
            ),
        )
        for extr in ["minimum", "maximum"]
    }

    return Dictionary(title=title, elements={**elements_avg, **elements_single_minmmax})


def _parameter_form_spec_aws_dynamodb_capacity() -> Dictionary:
    return Dictionary(
        title=Title("Levels on read/write capacity"),
        elements={
            "levels_read": DictElement(
                parameter_form=_fs_aws_dynamodb_capacity(Title("Levels on read capacity"), "RCU"),
            ),
            "levels_write": DictElement(
                parameter_form=_fs_aws_dynamodb_capacity(Title("Levels on write capacity"), "WCU"),
            ),
        },
    )


rule_spec_aws_dynamodb_capacity = CheckParameters(
    name="aws_dynamodb_capacity",
    title=Title("AWS/DynamoDB read/write capacity (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_dynamodb_capacity,
    condition=HostCondition(),
)


rule_spec_aws_v2_dynamodb_capacity = CheckParameters(
    name="aws_v2_dynamodb_capacity",
    title=Title("AWS v2/DynamoDB read/write capacity"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_dynamodb_capacity,
    condition=HostCondition(),
)


def _parameter_form_spec_aws_dynamodb_latency() -> Dictionary:
    return Dictionary(
        title=Title("Levels on latency"),
        elements={
            f"levels_seconds_{operation.lower()}_{statistic}": DictElement(
                parameter_form=TupleLevels(
                    title=Title(
                        "Upper levels on %(statistic)s latency of successful %(operation)s requests"
                    )
                    % {"statistic": statistic, "operation": operation},
                    elements=[
                        Float(title=Title("Warning at"), unit_symbol="ms"),
                        Float(title=Title("Critical at"), unit_symbol="ms"),
                    ],
                ),
            )
            for operation in ["Query", "GetItem", "PutItem"]
            for statistic in ["average", "maximum"]
        },
    )


rule_spec_aws_dynamodb_latency = CheckParameters(
    name="aws_dynamodb_latency",
    title=Title("AWS/DynamoDB latency (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_dynamodb_latency,
    condition=HostCondition(),
)


rule_spec_aws_v2_dynamodb_latency = CheckParameters(
    name="aws_v2_dynamodb_latency",
    title=Title("AWS v2/DynamoDB latency"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_dynamodb_latency,
    condition=HostCondition(),
)

# .
#   .--WAFV2---------------------------------------------------------------.
#   |                __        ___    _______     ______                   |
#   |                \ \      / / \  |  ___\ \   / /___ \                  |
#   |                 \ \ /\ / / _ \ | |_   \ \ / /  __) |                 |
#   |                  \ V  V / ___ \|  _|   \ V /  / __/                  |
#   |                   \_/\_/_/   \_\_|      \_/  |_____|                 |
#   |                                                                      |
#   '----------------------------------------------------------------------'


def _item_spec_aws_wafv2_limits() -> String:
    return String(
        title=Title("Region name"),
        help_text=Help(
            "An AWS region name such as 'eu-central-1' or 'CloudFront' for WAFs in "
            "front of CloudFront resources"
        ),
    )


def _parameter_form_spec_aws_wafv2_limits() -> Dictionary:
    return Dictionary(
        title=Title("Limits and levels"),
        elements={
            "web_acls": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Web ACLs"), 100, title_default=Title("Default limit set by AWS")
                ),
            ),
            "rule_groups": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Rule groups"), 100, title_default=Title("Default limit set by AWS")
                ),
            ),
            "ip_sets": DictElement(
                parameter_form=fs_aws_limits(
                    Title("IP sets"), 100, title_default=Title("Default limit set by AWS")
                ),
            ),
            "regex_pattern_sets": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Regex sets"), 10, title_default=Title("Default limit set by AWS")
                ),
            ),
            "web_acl_capacity_units": DictElement(
                parameter_form=fs_aws_limits(
                    Title("Web ACL capacity units (WCUs)"),
                    1500,
                    title_default=Title("Default limit set by AWS"),
                ),
            ),
        },
    )


rule_spec_aws_wafv2_limits = CheckParameters(
    name="aws_wafv2_limits",
    title=Title("AWS/WAFV2 limits (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_wafv2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_wafv2_limits()
    ),
)


rule_spec_aws_v2_wafv2_limits = CheckParameters(
    name="aws_v2_wafv2_limits",
    title=Title("AWS v2/WAFV2 limits"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_wafv2_limits,
    condition=HostAndItemCondition(
        item_title=Title("Region name"), item_form=_item_spec_aws_wafv2_limits()
    ),
)


def _parameter_form_spec_aws_wafv2_web_acl() -> Dictionary:
    return Dictionary(
        title=Title("Levels on Web ACL requests"),
        elements={
            "%s_requests_perc" % action: DictElement(
                parameter_form=TupleLevels(
                    title=Title("Upper levels on percentage of %(action)s requests")
                    % {"action": action},
                    elements=[
                        Percentage(title=Title("Warning at")),
                        Percentage(title=Title("Critical at")),
                    ],
                ),
            )
            for action in ["allowed", "blocked"]
        },
    )


rule_spec_aws_wafv2_web_acl = CheckParameters(
    name="aws_wafv2_web_acl",
    title=Title("AWS/WAFV2 web ACL requests (deprecated)"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_wafv2_web_acl,
    condition=HostCondition(),
)


rule_spec_aws_v2_wafv2_web_acl = CheckParameters(
    name="aws_v2_wafv2_web_acl",
    title=Title("AWS v2/WAFV2 web ACL requests"),
    topic=Topic.APPLICATIONS,
    parameter_form=_parameter_form_spec_aws_wafv2_web_acl,
    condition=HostCondition(),
)
