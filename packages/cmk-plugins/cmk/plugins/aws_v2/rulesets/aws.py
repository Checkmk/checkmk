#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The rule of the aws_v2 special agent.

The rule is put together from the public builders below. The Quick Setup of the new AWS
integration uses the same builders, so that the rule and the Quick Setup stay the same.
"""

# mypy: disable-error-code="type-arg"

from collections.abc import Mapping, Sequence
from typing import Final

from cmk.plugins.aws_v2.constants import AWS_REGIONS, SHOW_DEFAULT_SDK_CREDENTIALS_OPTION
from cmk.rulesets.v1 import Help, Label, Message, Title
from cmk.rulesets.v1.form_specs import (
    BooleanChoice,
    CascadingSingleChoice,
    CascadingSingleChoiceElement,
    DefaultValue,
    DictElement,
    Dictionary,
    FieldSize,
    FixedValue,
    InputHint,
    List,
    MatchingScope,
    MultipleChoice,
    MultipleChoiceElement,
    Password,
    Proxy,
    ProxySchema,
    RegularExpression,
    SingleChoice,
    SingleChoiceElement,
    String,
    validators,
)
from cmk.rulesets.v1.rule_specs import SpecialAgent, Topic

_ServiceSpec = tuple[str, Title, Mapping[str, DictElement]]

_GLOBAL_SERVICES: Final[list[_ServiceSpec]] = [
    ("ce", Title("Costs and usage (CE)"), {}),
]

_REGIONAL_SERVICES: Final[list[_ServiceSpec]] = [
    ("ec2", Title("Elastic Compute Cloud (EC2)"), {}),
    ("ebs", Title("Elastic Block Storage (EBS)"), {}),
    (
        "s3",
        Title("Simple Storage Service (S3)"),
        {
            "requests": DictElement(
                parameter_form=BooleanChoice(
                    title=Title("Request metrics"),
                    label=Label("Monitor request metrics using the filter EntireBucket"),
                    help_text=Help(
                        "In order to monitor S3 request metrics, you have to enable "
                        "request metrics in the AWS/S3 console, see the "
                        "<a href='https://docs.aws.amazon.com/AmazonS3/latest/userguide/metrics-configurations.html'>AWS/S3 documentation</a>. "
                        "This is a paid feature. Note that the filter name has to be "
                        "set to <tt>EntireBucket</tt>, as is recommended in the "
                        "<a href='https://docs.aws.amazon.com/AmazonS3/latest/userguide/configure-request-metrics-bucket.html'>documentation for a filter that applies to all objects</a>. "
                        "The special agent will use this filter name to query S3 request "
                        "metrics from the AWS API."
                    ),
                ),
                required=True,
            ),
        },
    ),
    ("glacier", Title("Amazon S3 Glacier (Glacier)"), {}),
    ("elb", Title("Classic load balancing (ELB)"), {}),
    ("elbv2", Title("Application and network load balancing (ELBv2)"), {}),
    ("rds", Title("Relational Database Service (RDS)"), {}),
    ("cloudwatch_alarms", Title("CloudWatch alarms"), {}),
    ("dynamodb", Title("DynamoDB"), {}),
    (
        "wafv2",
        Title("Web Application Firewall (WAFV2)"),
        {
            "cloudfront": DictElement(
                parameter_form=BooleanChoice(
                    title=Title("CloudFront WAFs"),
                    label=Label("Monitor CloudFront WAFs"),
                    help_text=Help(
                        "Include WAFs in front of CloudFront resources in the monitoring."
                    ),
                ),
                required=True,
            ),
        },
    ),
]

# These services need the aws_extended license option, and the aws_v2_extended package adds
# them. Their names are also listed here: in an edition without the package, a rule that was
# saved with them must still load.
_EXTENDED_GLOBAL_SERVICE_NAMES: Final = ("route53", "cloudfront")
_EXTENDED_REGIONAL_SERVICE_NAMES: Final = ("aws_lambda", "sns", "ecs", "elasticache")

try:
    from cmk.plugins.aws_v2_extended.rulesets.aws_services import (  # type: ignore[import-not-found, unused-ignore]
        EXTENDED_GLOBAL_SERVICES,
        EXTENDED_REGIONAL_SERVICES,
    )

    _GLOBAL_SERVICES.extend(EXTENDED_GLOBAL_SERVICES)
    _REGIONAL_SERVICES.extend(EXTENDED_REGIONAL_SERVICES)
except ImportError:
    pass

_GLOBAL_SERVICE_REGIONS: Final = ("us-gov-east-1", "us-gov-west-1", "cn-north-1", "cn-northwest-1")


def _region_to_formspec_name(region: str) -> str:
    # Form spec names must be Python identifiers.
    return region.replace("-", "_")


def _region_elements() -> Sequence[MultipleChoiceElement]:
    # GovCloud regions go last.
    regions = sorted(AWS_REGIONS, key=lambda region: ("GovCloud" in region[1], region[1]))
    return [
        MultipleChoiceElement(
            name=_region_to_formspec_name(region_id),
            title=Title("%(region_name)s | %(region_id)s")
            % {"region_name": region_name, "region_id": region_id},
        )
        for region_id, region_name in regions
    ]


def _validate_no_aws_prefix(value: str) -> None:
    if value.startswith("aws:"):
        raise validators.ValidationError(Message("Do not use the 'aws:' prefix."))


def _validate_unique_tag_keys(tags: Sequence[Mapping[str, object]]) -> None:
    keys = [tag["key"] for tag in tags]
    if len(keys) != len(set(keys)):
        raise validators.ValidationError(
            Message("Each tag key must be unique and cannot be used multiple times.")
        )


_ROLE_NAME_FORMAT = validators.MatchRegex(
    # \x21-\x2e\x30-\x7e is the printable ASCII range without "/".
    # AWS allows it in a role path, see the Path parameter in
    # https://docs.aws.amazon.com/IAM/latest/APIReference/API_CreateRole.html
    r"^([\x21-\x2e\x30-\x7e]+/)*[A-Za-z0-9_+=,.@-]{1,64}\Z",
    Message(
        "An IAM role name contains up to 64 characters: letters, digits and "
        "_+=,.@-. You can put a path in front of the name. The path must end "
        "with a slash and must not start with one, for example "
        "monitoring/CheckmkMonitoring."
    ),
)


def _validate_role_name(value: str) -> None:
    # A name copied from a chat or a ticket often brings a space along, which the
    # format message alone does not reveal.
    if value != value.strip():
        raise validators.ValidationError(
            Message("The role name must not start or end with whitespace characters.")
        )
    _ROLE_NAME_FORMAT(value)


def _validate_unique_account_ids(account_ids: Sequence[str]) -> None:
    if len(account_ids) != len(set(account_ids)):
        raise validators.ValidationError(Message("Each account ID may appear only once."))


def _tags(title: Title | None = None) -> List:
    return List(
        title=title,
        help_text=Help(
            "For information on AWS tag configuration, visit "
            "https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/Using_Tags.html"
        ),
        element_template=Dictionary(
            elements={
                "key": DictElement(
                    parameter_form=String(
                        title=Title("Key"),
                        custom_validate=(
                            validators.LengthInRange(min_value=1, max_value=128),
                            _validate_no_aws_prefix,
                        ),
                    ),
                    required=True,
                ),
                "values": DictElement(
                    parameter_form=List(
                        element_template=String(
                            label=Label("Value"),
                            custom_validate=(
                                validators.LengthInRange(max_value=256),
                                _validate_no_aws_prefix,
                            ),
                        ),
                        add_element_label=Label("Add new value"),
                        remove_element_label=Label("Remove value"),
                        no_element_label=Label("No values defined"),
                        editable_order=False,
                        custom_validate=(validators.LengthInRange(min_value=1),),
                    ),
                    required=True,
                ),
            },
        ),
        add_element_label=Label("Add new tag"),
        remove_element_label=Label("Remove tag"),
        no_element_label=Label("No tags defined"),
        editable_order=False,
        custom_validate=(
            _validate_unique_tag_keys,
            validators.LengthInRange(
                max_value=50, error_msg=Message("The maximum number of tags per resource is 50.")
            ),
        ),
    )


def _names(label: Label) -> List:
    return List(
        element_template=String(
            label=label, custom_validate=(validators.LengthInRange(min_value=1),)
        ),
        add_element_label=Label("Add new name"),
        remove_element_label=Label("Remove name"),
        no_element_label=Label("No names defined"),
        editable_order=False,
        custom_validate=(validators.LengthInRange(min_value=1),),
    )


def _limits() -> DictElement:
    return DictElement(
        parameter_form=BooleanChoice(
            title=Title("Service limits"),
            label=Label("Monitor service limits"),
            help_text=Help(
                "If limits are monitored, all instances will be fetched "
                "regardless of any name or tag restrictions that may have been "
                "configured."
            ),
            prefill=DefaultValue(True),
        ),
        required=True,
    )


def _service(
    title: Title,
    options: Mapping[str, DictElement],
    *,
    filterable: bool,
    prefill: str,
) -> DictElement:
    elements: list[CascadingSingleChoiceElement] = [
        CascadingSingleChoiceElement(
            name="none",
            title=Title("Do not monitor service"),
            parameter_form=FixedValue(value=None),
        ),
        CascadingSingleChoiceElement(
            name="all",
            title=(
                Title("Gather all service instances and restrict by overall AWS tags")
                if filterable
                else Title("Monitor service")
            ),
            parameter_form=Dictionary(elements=options),
        ),
    ]
    if filterable:
        elements += [
            CascadingSingleChoiceElement(
                name="tags",
                title=Title("Use explicit AWS service tags and overrule overall AWS tags"),
                parameter_form=Dictionary(
                    elements={
                        "tags": DictElement(parameter_form=_tags(), required=True),
                        **options,
                    },
                ),
            ),
            CascadingSingleChoiceElement(
                name="names",
                title=Title("Use explicit service names and ignore overall AWS tags"),
                parameter_form=Dictionary(
                    elements={
                        "names": DictElement(
                            parameter_form=_names(Label("Service name")), required=True
                        ),
                        **options,
                    },
                ),
            ),
        ]
    return DictElement(
        parameter_form=CascadingSingleChoice(
            title=title,
            help_text=Help(
                "<b>Gather all service instances and restrict by overall AWS tags:</b><br>"
                "If overall tags are specified, then all service instances will be "
                "filtered by those tags. Otherwise, all instances will be collected.<br><br>"
                "<b>Use explicit AWS service tags and overrule overall AWS tags:</b><br>"
                "Specify explicit tags for these services. The overall tags will be "
                "ignored for these services.<br><br>"
                "<b>Use explicit service names and ignore overall AWS tags:</b><br>"
                "Use this option to specify explicit names. The overall tags will be "
                "ignored for these services."
            )
            if filterable
            else None,
            elements=elements,
            prefill=DefaultValue(prefill),
        ),
        required=True,
    )


def _cloudwatch_alarms(title: Title) -> DictElement:
    # Alarms are selected by their names only.
    options = {"limits": _limits()}
    return DictElement(
        parameter_form=CascadingSingleChoice(
            title=title,
            elements=[
                CascadingSingleChoiceElement(
                    name="none",
                    title=Title("Do not monitor service"),
                    parameter_form=FixedValue(value=None),
                ),
                CascadingSingleChoiceElement(
                    name="all",
                    title=Title("Gather all"),
                    parameter_form=Dictionary(elements=options),
                ),
                CascadingSingleChoiceElement(
                    name="names",
                    title=Title("Use explicit names"),
                    parameter_form=Dictionary(
                        elements={
                            "names": DictElement(
                                parameter_form=_names(Label("Alarm name")), required=True
                            ),
                            **options,
                        },
                    ),
                ),
            ],
            prefill=DefaultValue("all"),
        ),
        required=True,
    )


def _global_service(name: str, title: Title, options: Mapping[str, DictElement]) -> DictElement:
    # Costs and usage cannot be restricted to tags or names.
    return _service(title, options, filterable=name != "ce", prefill="none")


def _regional_service(name: str, title: Title, options: Mapping[str, DictElement]) -> DictElement:
    if name == "cloudwatch_alarms":
        return _cloudwatch_alarms(title)
    return _service(title, {**options, "limits": _limits()}, filterable=True, prefill="all")


def configuration_access_key() -> Mapping[str, DictElement]:
    return {
        "access_key_id": DictElement(
            parameter_form=String(
                title=Title("The access key ID for your AWS account"),
                field_size=FieldSize.LARGE,
                custom_validate=(validators.LengthInRange(min_value=1),),
            ),
            required=True,
        ),
        "secret_access_key": DictElement(
            parameter_form=Password(
                title=Title("The secret access key for your AWS account"),
                custom_validate=(validators.LengthInRange(min_value=1),),
            ),
            required=True,
        ),
    }


def _named_profile() -> Mapping[str, DictElement]:
    return {
        "profile_name": DictElement(
            parameter_form=String(
                title=Title("Profile name"),
                help_text=Help(
                    "The name of a profile in <tt>~/.aws/config</tt>, for example "
                    "<tt>checkmk</tt> for the section <tt>[profile checkmk]</tt>. "
                    "The file is read on the system that runs the agent: the Checkmk "
                    "site, or the Relay if the host is monitored through one. Every site "
                    "and Relay that monitors this host needs a profile of this name."
                ),
                field_size=FieldSize.MEDIUM,
                custom_validate=(validators.LengthInRange(min_value=1),),
            ),
            required=True,
        ),
    }


def _accounts(single_title: Title, single_help: Help) -> Mapping[str, DictElement]:
    return {
        "accounts": DictElement(
            parameter_form=CascadingSingleChoice(
                title=Title("Accounts"),
                help_text=Help(
                    "<b>%(single_help)s:</b> monitor the account these credentials belong to, "
                    "with their own permissions or with a role in that account. Its data goes to "
                    "a piggyback host named aws_account_ followed by its account ID.<br>"
                    "<b>List of accounts:</b> monitor several accounts with this one "
                    "rule. Every listed account needs a role with the same name that these "
                    "credentials may assume. The data of each account goes to a piggyback host "
                    "named aws_account_ followed by its account ID.<br>"
                    "<b>All accounts in the organization:</b> like the list, but the agent queries "
                    "AWS Organizations for the accounts on every run, so new accounts are "
                    "monitored without changing the rule. Suspended and closed accounts are "
                    "skipped, and so is the management account unless you include it."
                )
                % {"single_help": single_help},
                elements=[
                    CascadingSingleChoiceElement(
                        name="single",
                        title=single_title,
                        parameter_form=Dictionary(elements=_single_account()),
                    ),
                    CascadingSingleChoiceElement(
                        name="list",
                        title=Title("List of accounts"),
                        parameter_form=Dictionary(elements=_account_list()),
                    ),
                    CascadingSingleChoiceElement(
                        name="organization",
                        title=Title("All accounts in the organization"),
                        parameter_form=Dictionary(elements=_organization()),
                    ),
                ],
                prefill=DefaultValue("single"),
            ),
            required=True,
        ),
    }


def _account_id() -> String:
    return String(
        field_size=FieldSize.SMALL,
        custom_validate=(
            validators.MatchRegex(
                r"^[0-9]{12}$", Message("An AWS account ID has exactly 12 digits.")
            ),
        ),
    )


def _single_account() -> Mapping[str, DictElement]:
    return {
        "assume_role": DictElement(
            parameter_form=Dictionary(
                title=Title("Assume a role in this account"),
                help_text=Help(
                    "Check this when the login itself may only assume a role and the read "
                    "permissions are in a role in the same account, for example an IAM user that "
                    "may only call <tt>sts:AssumeRole</tt>. The agent finds the account ID of the "
                    "login with <tt>sts:GetCallerIdentity</tt>, so you do not enter it. Leave this "
                    "unchecked to monitor the account with the permissions of the login."
                ),
                elements=_spoke_role(Title("Name"), Title("External ID")),
            ),
        ),
    }


def _account_list() -> Mapping[str, DictElement]:
    return {
        "account_ids": DictElement(
            parameter_form=List(
                title=Title("Account IDs"),
                element_template=_account_id(),
                custom_validate=(
                    validators.LengthInRange(min_value=1),
                    _validate_unique_account_ids,
                ),
            ),
            required=True,
        ),
        **_spoke_role(
            Title("Role name in every account"),
            Title("External ID of the role in every account"),
        ),
    }


def _organization() -> Mapping[str, DictElement]:
    return {
        "account_list_role": DictElement(
            parameter_form=Dictionary(
                title=Title("Role that lists the accounts"),
                help_text=Help(
                    "A role in the management account that may call "
                    "<tt>organizations:ListAccounts</tt>. The credentials assume it only to "
                    "list the accounts. The role in each account is still assumed directly "
                    "from the credentials. Leave this unchecked when the credentials may list "
                    "the accounts themselves, for example as a delegated administrator."
                ),
                elements={
                    "arn": DictElement(
                        parameter_form=String(
                            title=Title("ARN"),
                            field_size=FieldSize.LARGE,
                            custom_validate=(
                                validators.MatchRegex(
                                    r"^arn:[\w-]+:iam::[0-9]{12}:role/.*",
                                    Message(
                                        "Enter the ARN of an IAM role, for example "
                                        "arn:aws:iam::123456789012:role/CheckmkAccountList."
                                    ),
                                ),
                            ),
                        ),
                        required=True,
                    ),
                    "external_id": _external_id(
                        Title("External ID of this role"),
                        Help(
                            "Sent only when the credentials assume this role. Set it when the "
                            "trust policy of this role requires one."
                        ),
                    ),
                },
            ),
        ),
        **_spoke_role(
            Title("Role name in every account"),
            Title("External ID of the role in every account"),
        ),
        "exclude_management_account": DictElement(
            required=True,
            parameter_form=BooleanChoice(
                title=Title("Management account"),
                label=Label("Exclude the management account"),
                help_text=Help(
                    "Checked, the rule skips the management account of the organization. "
                    "It usually has no monitoring role, and AWS advises keeping workloads "
                    "out of it. Uncheck this only if the management account has the role too."
                ),
                prefill=DefaultValue(True),
            ),
        ),
        "excluded_account_ids": DictElement(
            parameter_form=List(
                title=Title("Excluded account IDs"),
                help_text=Help(
                    "Accounts in the organization that this rule does not monitor, for "
                    "example accounts without a role of that name."
                ),
                element_template=_account_id(),
                custom_validate=(_validate_unique_account_ids,),
            ),
        ),
    }


def _spoke_role(role_title: Title, external_id_title: Title) -> Mapping[str, DictElement]:
    return {
        "role": DictElement(
            parameter_form=Dictionary(
                elements={
                    "name": DictElement(
                        parameter_form=String(
                            title=role_title,
                            help_text=Help(
                                "For example <tt>CheckmkMonitoring</tt>. If the role has a "
                                "path, put the path in front of the name, without the leading "
                                "slash, for example <tt>monitoring/CheckmkMonitoring</tt>."
                            ),
                            custom_validate=(_validate_role_name,),
                        ),
                        required=True,
                    ),
                    "external_id": _external_id(
                        external_id_title,
                        Help(
                            "Sent when the credentials assume the role. With several accounts, "
                            "the same ID goes to the role in each of them. Set it when the trust "
                            "policy of the role requires one. A rule on this site can then use "
                            "the role only if it knows the ID."
                        ),
                    ),
                },
            ),
            required=True,
        ),
    }


def _external_id(title: Title, help_text: Help) -> DictElement:
    # A String, not a Password: AWS does not treat the external ID as a secret.
    # Without the hub credentials it grants nothing. It only keeps a rule that does
    # not know it from using the roles through the hub login that all rules share.
    # A masked value would also keep admins from checking it against the trust policy.
    return DictElement(
        parameter_form=String(
            title=title,
            help_text=help_text
            + Help(
                " It is not a secret: it is stored and passed in plain text, so every user "
                "who can read this rule can copy it."
            ),
            custom_validate=(validators.LengthInRange(min_value=1),),
        ),
    )


def _native_identity() -> Mapping[str, DictElement]:
    return {
        "identity": DictElement(
            parameter_form=SingleChoice(
                title=Title("Checkmk runs on"),
                help_text=Help(
                    "<b>EC2 instance:</b> the instance profile of the EC2 instance that Checkmk "
                    "runs on, from the instance metadata service.<br>"
                    "<b>EKS pod or ECS task:</b> the role of the pod, from EKS Pod Identity or IAM "
                    "roles for service accounts (IRSA), or the task role on ECS. The agent never "
                    "uses the role of the node or host instead: without a role of its own, it "
                    "stops with an error."
                ),
                elements=[
                    SingleChoiceElement(
                        name="instance",  # IMDS
                        title=Title("EC2 instance"),
                    ),
                    SingleChoiceElement(
                        name="workload",  # EKS pod identity, IRSA, ECS task role
                        title=Title("EKS pod or ECS task"),
                    ),
                ],
            ),
            required=True,
        ),
    }


def _authentication_help() -> Help:
    help_text = Help(
        "Choose how Checkmk logs in to AWS. Then choose the accounts to monitor under "
        "<b>Accounts</b>.<br><br>"
        "<b>IAM role of the server (Checkmk on AWS)</b>: the role of the EC2 "
        "instance, EKS pod or ECS task Checkmk runs on. No secret is stored. "
        "<br>"
        "<b>AWS profile</b>: a profile in <tt>~/.aws/config</tt> of the site user. "
        "Also works outside AWS."
        "<br>"
    )
    if SHOW_DEFAULT_SDK_CREDENTIALS_OPTION:
        help_text += Help(
            "<b>Default SDK credentials</b>: the first credentials the AWS SDK finds, "
            "for example in environment variables. The rule does not show which "
            "credentials are used, and they can change without anyone editing the rule. "
            "Set environment variables in <tt>~/etc/environment</tt> of the site and "
            "restart the site. <b>Warning:</b> on EKS or ECS without a role for the pod or "
            "task, it can use the role of the node or host, which every workload there "
            "shares. Choose <b>IAM role of the server (Checkmk on AWS)</b> there instead."
            "<br>"
        )
    return help_text + Help(
        "<b>Access key</b>: the access key of an IAM user."
        "<br>"
        "Without an access key, the agent takes the credentials from the system "
        "that runs it: the Checkmk site, or the Relay if the host is monitored "
        "through one.<br>"
        "Checkmk needs read permissions in every account it monitors. For details on "
        "how to set up the necessary permissions refer to the user guide section on "
        "<a href='https://docs.checkmk.com/latest/en/monitoring_aws.html#preparation'>"
        "Preparing AWS for Checkmk</a>."
    )


def _default_sdk_credentials() -> list[CascadingSingleChoiceElement]:
    if not SHOW_DEFAULT_SDK_CREDENTIALS_OPTION:
        return []
    return [
        CascadingSingleChoiceElement(
            name="default_sdk",
            title=Title("Default SDK credentials"),
            parameter_form=Dictionary(
                elements=_accounts(
                    Title("Account of the credentials found"),
                    Help("Account of the credentials found"),
                )
            ),
        )
    ]


def configuration_authentication(
    prefill: DefaultValue[str] | InputHint[Title] = InputHint(Title("Please choose")),
) -> Mapping[str, DictElement]:
    return {
        "auth": DictElement(
            parameter_form=CascadingSingleChoice(
                title=Title("Authentication type"),
                help_text=_authentication_help(),
                elements=[
                    CascadingSingleChoiceElement(
                        name="native",
                        title=Title("IAM role of the server (Checkmk on AWS)"),
                        parameter_form=Dictionary(
                            elements={
                                **_native_identity(),
                                **_accounts(
                                    Title("Account of the instance, pod, or task"),
                                    Help("Account of the instance, pod, or task"),
                                ),
                            }
                        ),
                    ),
                    CascadingSingleChoiceElement(
                        name="profile",
                        title=Title("AWS profile"),
                        parameter_form=Dictionary(
                            elements={
                                **_named_profile(),
                                **_accounts(
                                    Title("Account of the profile"),
                                    Help("Account of the profile"),
                                ),
                            }
                        ),
                    ),
                    *_default_sdk_credentials(),
                    CascadingSingleChoiceElement(
                        name="access_key",
                        title=Title("Access key"),
                        parameter_form=Dictionary(
                            elements={
                                **configuration_access_key(),
                                **_accounts(
                                    Title("Account of the access key"),
                                    Help("Account of the access key"),
                                ),
                            }
                        ),
                    ),
                ],
                prefill=prefill,
            ),
            required=True,
        ),
        "global_service_region": DictElement(
            parameter_form=SingleChoice(
                title=Title("Use custom region for global AWS services"),
                help_text=Help(
                    "us-gov-* or cn-* regions have their own global services and may not reach "
                    "the default one."
                ),
                elements=[
                    SingleChoiceElement(
                        name="default", title=Title("default (all normal AWS regions)")
                    ),
                    *(
                        SingleChoiceElement(
                            name=_region_to_formspec_name(region),
                            title=Title("%(region)s") % {"region": region},
                        )
                        for region in _GLOBAL_SERVICE_REGIONS
                    ),
                ],
                prefill=DefaultValue("default"),
            ),
            required=True,
        ),
        "proxy_details": DictElement(
            parameter_form=Dictionary(
                title=Title("Proxy server details"),
                elements={
                    "proxy": DictElement(
                        parameter_form=Proxy(
                            title=Title("Proxy"),
                            allowed_schemas=frozenset({ProxySchema.HTTP, ProxySchema.HTTPS}),
                        ),
                        required=True,
                    ),
                    "proxy_credential_process": DictElement(
                        parameter_form=BooleanChoice(
                            label=Label("Pass the proxy to the credential_process"),
                            help_text=Help(
                                "Without this, only the calls of the agent itself follow the "
                                "proxy setting. With this, the agent also passes it to a "
                                "<tt>credential_process</tt> of the AWS config profile: for an "
                                "explicit proxy it sets <tt>HTTPS_PROXY</tt>, for no proxy it "
                                "sets <tt>NO_PROXY</tt> to <tt>*</tt>, and with the proxy from "
                                "the environment the command already gets that environment. "
                                "Whether the command uses these variables is up to the "
                                "command: <tt>aws_signing_helper</tt> of IAM Roles Anywhere "
                                "needs <tt>--with-proxy</tt>. <tt>HTTPS_PROXY</tt> contains the "
                                "username and password of the proxy, so the command can read "
                                "them."
                            ),
                        ),
                        required=True,
                    ),
                },
            ),
        ),
    }


def configuration_regions_and_tags() -> Mapping[str, DictElement]:
    return {
        "regions": DictElement(
            parameter_form=MultipleChoice(
                title=Title("Regions to monitor"),
                elements=_region_elements(),
            ),
            required=True,
        ),
        "overall_tags": DictElement(
            parameter_form=_tags(Title("Restrict monitoring services by one of these AWS tags")),
        ),
        "import_tags": DictElement(
            parameter_form=CascadingSingleChoice(
                title=Title("Import tags as host labels"),
                help_text=Help(
                    "Enable this option to import the AWS tags of the monitored resources "
                    "as host labels for their piggyback hosts. The label syntax is "
                    "'cmk/aws/tag/{key}:{value}'.<br>Independent of this option, every AWS "
                    "piggyback host is given the host label 'cmk/aws/account', and the host "
                    "of a resource is given labels for its service, name, resource ID and "
                    "region, for example 'cmk/aws/service:rds'. If AWS gives the ARN of the "
                    "resource, its host is also given the label 'cmk/aws/arn' with the ARN "
                    "unchanged, for example "
                    "'cmk/aws/arn:arn:aws:rds:eu-central-1:123456789012:db:my-db'. AWS gives no "
                    "ARN for EC2 instances, classic load balancers and S3 buckets. The "
                    "piggyback hosts for EC2 "
                    "instances are also given the host label 'cmk/aws/ec2:instance'.<br>You "
                    "can further restrict the imported tags by specifying a pattern which "
                    "Checkmk searches for in the key of the AWS tag, or you can disable the "
                    "import of AWS tags altogether."
                ),
                elements=[
                    CascadingSingleChoiceElement(
                        name="all_tags",
                        title=Title("Import all valid tags"),
                        parameter_form=FixedValue(value=None),
                    ),
                    CascadingSingleChoiceElement(
                        name="filter_tags",
                        title=Title("Filter valid tags by key pattern"),
                        parameter_form=RegularExpression(
                            predefined_help_text=MatchingScope.INFIX,
                            custom_validate=(validators.LengthInRange(min_value=1),),
                        ),
                    ),
                    CascadingSingleChoiceElement(
                        name="ignore_tags",
                        title=Title("Do not import tags"),
                        parameter_form=FixedValue(value=None),
                    ),
                ],
                prefill=DefaultValue("all_tags"),
            ),
            required=True,
        ),
    }


def _not_configurable(names: Sequence[str], elements: Mapping[str, DictElement]) -> tuple[str, ...]:
    return tuple(name for name in names if name not in elements)


def configuration_services() -> Mapping[str, DictElement]:
    global_services = {
        name: _global_service(name, title, options) for name, title, options in _GLOBAL_SERVICES
    }
    regional_services = {
        name: _regional_service(name, title, options) for name, title, options in _REGIONAL_SERVICES
    }
    return {
        "global_services": DictElement(
            parameter_form=Dictionary(
                title=Title("Global services to monitor"),
                elements=global_services,
                ignored_elements=_not_configurable(_EXTENDED_GLOBAL_SERVICE_NAMES, global_services),
            ),
            required=True,
        ),
        "regional_services": DictElement(
            parameter_form=Dictionary(
                title=Title("Services per region to monitor"),
                elements=regional_services,
                ignored_elements=_not_configurable(
                    _EXTENDED_REGIONAL_SERVICE_NAMES, regional_services
                ),
            ),
            required=True,
        ),
    }


def configuration_piggyback_naming() -> Mapping[str, DictElement]:
    return {
        "piggyback_naming_convention": DictElement(
            required=True,
            parameter_form=Dictionary(
                title=Title("Piggyback host names"),
                elements={
                    "ec2": DictElement(
                        required=True,
                        parameter_form=CascadingSingleChoice(
                            title=Title("EC2 instance piggyback names"),
                            help_text=Help(
                                "Each EC2 instance creates a piggyback host.<br><b>Note:</b> "
                                "Not every host name is pingable and changing the piggyback name "
                                "will reset the piggyback host.<br><br><b>IP - Region - Instance "
                                'ID:</b><br>The name consists of "{Private IPv4 '
                                'address}-{Region}-{Instance ID}". This uniquely identifies the '
                                "EC2 instance. It is not possible to ping this host name."
                                "<br><br><b>AWS tag:</b><br>The name is the value of the AWS tag "
                                "with the key that you enter. By default, <tt>_</tt> and the "
                                "instance ID are added."
                            ),
                            elements=[
                                CascadingSingleChoiceElement(
                                    name="ip_region_instance",
                                    title=Title("IP - region - instance ID"),
                                    parameter_form=FixedValue(value=None),
                                ),
                                CascadingSingleChoiceElement(
                                    name="private_dns_name",
                                    title=Title("Private IP DNS name"),
                                    parameter_form=FixedValue(value=None),
                                ),
                                CascadingSingleChoiceElement(
                                    name="aws_tag",
                                    title=Title("AWS tag"),
                                    parameter_form=Dictionary(
                                        elements={
                                            "key": DictElement(
                                                required=True,
                                                parameter_form=String(
                                                    title=Title("Tag key"),
                                                    help_text=Help(
                                                        "The key of the AWS tag whose value is the host "
                                                        "name. AWS tag keys are case-sensitive, so the key "
                                                        "must match exactly: <tt>Name</tt> does not match "
                                                        "<tt>name</tt>."
                                                        "<br><br>Checkmk replaces each character that a "
                                                        "host name cannot contain with <tt>_</tt>. A host "
                                                        "name can contain only the letters a-z and A-Z, the "
                                                        "digits 0-9, <tt>-</tt>, <tt>_</tt> and <tt>.</tt>. "
                                                        "For example, the tag value <tt>web server/01</tt> "
                                                        "gives the host name <tt>web_server_01</tt>, and "
                                                        "<tt>Müller</tt> gives <tt>M_ller</tt>."
                                                        "<br><br>An EC2 instance gets no host if it does "
                                                        "not have the tag, or if the tag value is empty, "
                                                        "longer than 240 characters (220 characters with "
                                                        "the instance ID) or starts with <tt>-</tt> or "
                                                        "<tt>.</tt>."
                                                    ),
                                                    prefill=DefaultValue("Name"),
                                                    custom_validate=(
                                                        validators.LengthInRange(
                                                            min_value=1, max_value=128
                                                        ),
                                                    ),
                                                ),
                                            ),
                                            "add_instance_id": DictElement(
                                                required=True,
                                                parameter_form=BooleanChoice(
                                                    label=Label(
                                                        "Add the instance ID to the host name"
                                                    ),
                                                    help_text=Help(
                                                        "Tag values do not have to be unique. If two or "
                                                        "more EC2 instances in the same region and account "
                                                        "get the same host name, none of them is "
                                                        "monitored, and the service <i>AWS agent info</i> "
                                                        "reports it as CRIT. Instances in different "
                                                        "regions or accounts with the same host name share "
                                                        "one host. With this option, each "
                                                        "host name ends with <tt>_</tt> and the instance "
                                                        "ID, for example "
                                                        "<tt>web01_i-0abc12345def67890</tt>. Then each "
                                                        "EC2 instance gets its own host name."
                                                    ),
                                                    prefill=DefaultValue(True),
                                                ),
                                            ),
                                        },
                                    ),
                                ),
                            ],
                            prefill=DefaultValue("ip_region_instance"),
                        ),
                    ),
                    "non_ec2": DictElement(
                        required=True,
                        parameter_form=CascadingSingleChoice(
                            title=Title("Non-EC2 piggyback host names"),
                            help_text=Help(
                                "Enabling unique host name computation lets Checkmk "
                                "create unique host names for piggyback hosts.<br><br>"
                                "If this option is <b>disabled</b>, the object name is used as the "
                                "piggyback host name, mostly unchanged from AWS (except for "
                                "replacing invalid characters by an underscore). However, when "
                                "more than one monitored AWS object has the same name, it can lead "
                                "to unexpected results. <br><br>"
                                "If this option is <b>enabled</b>, Checkmk "
                                "will append a unique ID to each host name. In this case, there are "
                                "two piggyback host name templates to choose from, described below. "
                                "This option applies only to objects which are <i>not</i> EC2 "
                                "instances."
                                "<ul>"
                                "  <li>"
                                "    <b>Short:</b> <tt>[object name from AWS]_[unique id]</tt>"
                                "    <ul>"
                                "      <li>example: <b><tt>my-s3-bucket_3f40ba0d</tt></b>"
                                "    </ul>"
                                "  </li>"
                                "  <li>"
                                "    <b>Long:</b> "
                                "    <tt>aws_[object type]_[object name from AWS]_[unique id]</tt>"
                                "    <ul>"
                                "      <li>example: <b><tt>aws_s3_my-s3-bucket_3f40ba0d</tt></b>"
                                "    </ul>"
                                "  </li>"
                                "</ul>"
                                "The unique id is a truncated SHA256 of the object's ARN "
                                "when an ARN is provided by AWS. In all other cases it is "
                                "computed internally by Checkmk using the available "
                                "(permanent) information about the object."
                            ),
                            prefill=DefaultValue("enabled"),
                            elements=[
                                CascadingSingleChoiceElement(
                                    name="disabled",
                                    title=Title("Disable unique piggyback host name computation"),
                                    parameter_form=FixedValue(value=None),
                                ),
                                CascadingSingleChoiceElement(
                                    name="enabled",
                                    title=Title("Enable unique piggyback host name computation"),
                                    parameter_form=Dictionary(
                                        elements={
                                            "template": DictElement(
                                                parameter_form=SingleChoice(
                                                    title=Title("Unique host name template"),
                                                    elements=[
                                                        SingleChoiceElement(
                                                            name="short", title=Title("Short")
                                                        ),
                                                        SingleChoiceElement(
                                                            name="long", title=Title("Long")
                                                        ),
                                                    ],
                                                    prefill=DefaultValue("long"),
                                                ),
                                                required=True,
                                            ),
                                        },
                                    ),
                                ),
                            ],
                        ),
                    ),
                },
            ),
        ),
    }


def formspec() -> Dictionary:
    return Dictionary(
        elements={
            **configuration_authentication(),
            **configuration_regions_and_tags(),
            **configuration_services(),
            **configuration_piggyback_naming(),
        },
    )


rule_spec_aws_v2 = SpecialAgent(
    name="aws_v2",
    title=Title("Amazon Web Services (AWS)"),
    topic=Topic.CLOUD,
    parameter_form=formspec,
)
