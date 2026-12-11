#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Mapping, Sequence
from typing import assert_never, Literal

from pydantic import BaseModel

from cmk.server_side_calls.v1 import (
    EnvProxy,
    HostConfig,
    NoProxy,
    Secret,
    SpecialAgentCommand,
    SpecialAgentConfig,
    URLProxy,
)


class AccessKey(BaseModel):
    access_key_id: str
    secret_access_key: Secret


class SpokeRole(BaseModel):
    name: str
    external_id: str | None = None


class AccountListRole(BaseModel):
    arn: str
    external_id: str | None = None


class SameAccountRole(BaseModel):
    role: SpokeRole


class SingleAccount(BaseModel):
    assume_role: SameAccountRole | None = None


class AccountList(BaseModel):
    account_ids: list[str]
    role: SpokeRole


class OrganizationAccounts(BaseModel):
    role: SpokeRole
    exclude_management_account: bool = True
    excluded_account_ids: list[str] = []
    account_list_role: AccountListRole | None = None


Accounts = (
    tuple[Literal["single"], SingleAccount]
    | tuple[Literal["list"], AccountList]
    | tuple[Literal["organization"], OrganizationAccounts]
)


class AccessKeyLogin(AccessKey):
    accounts: Accounts = ("single", SingleAccount())


class NativeIdentity(BaseModel):
    """IMDS, IRSA, EKS pod identity, ECS task role"""

    identity: Literal["instance", "workload"]
    accounts: Accounts = ("single", SingleAccount())


class NamedProfile(BaseModel):
    profile_name: str
    accounts: Accounts = ("single", SingleAccount())


class DefaultCredentials(BaseModel):
    """The default credential chain of the AWS SDK"""

    accounts: Accounts = ("single", SingleAccount())


class ProxyDetails(BaseModel):
    proxy: URLProxy | NoProxy | EnvProxy | None = None
    proxy_credential_process: bool = False


class Tag(BaseModel):
    key: str
    values: list[str]


class ServiceOptions(BaseModel):
    names: list[str] = []
    tags: list[Tag] = []
    limits: bool = False
    # S3 only
    requests: bool = False
    # WAFV2 only
    cloudfront: bool = False
    # CloudFront only
    host_assignment: Literal["aws_host", "domain_host", "distribution_host"] = "aws_host"


ServiceSelection = (
    tuple[Literal["none"], None] | tuple[Literal["all", "tags", "names"], ServiceOptions]
)


class TagNaming(BaseModel):
    key: str
    add_instance_id: bool


EC2PiggybackNaming = (
    tuple[Literal["ip_region_instance", "private_dns_name"], None]
    | tuple[Literal["aws_tag"], TagNaming]
)
"""How EC2 instances get their host names. "aws_tag" comes with the tag settings."""


class NonEC2PiggybackTemplate(BaseModel):
    template: Literal["short", "long"]


NonEC2PiggybackTemplateNaming = (
    tuple[Literal["disabled"], None] | tuple[Literal["enabled"], NonEC2PiggybackTemplate]
)


class PiggybackNamingConvention(BaseModel):
    ec2: EC2PiggybackNaming
    non_ec2: NonEC2PiggybackTemplateNaming


class AwsParams(BaseModel):
    auth: (
        tuple[Literal["access_key"], AccessKeyLogin]
        | tuple[Literal["native"], NativeIdentity]
        | tuple[Literal["profile"], NamedProfile]
        | tuple[Literal["default_sdk"], DefaultCredentials]
    )
    global_service_region: str = "default"
    proxy_details: ProxyDetails | None = None
    regions: list[str] = []
    overall_tags: list[Tag] = []
    import_tags: (
        tuple[Literal["all_tags"], None]
        | tuple[Literal["filter_tags"], str]
        | tuple[Literal["ignore_tags"], None]
    ) = ("all_tags", None)
    global_services: Mapping[str, ServiceSelection] = {}
    regional_services: Mapping[str, ServiceSelection] = {}
    piggyback_naming_convention: PiggybackNamingConvention
    connection_test: bool = False  # only used by the Quick Setup


def _region_from_formspec_name(formspec_name: str) -> str:
    # Form spec names must be Python identifiers, so the rule stores "eu_central_1".
    return formspec_name.replace("_", "-")


def _service_from_formspec_name(formspec_name: str) -> str:
    # "lambda" is a Python keyword, so the rule stores it as "aws_lambda".
    return "lambda" if formspec_name == "aws_lambda" else formspec_name


def _auth_args(
    auth: AccessKey | NativeIdentity | NamedProfile | DefaultCredentials,
) -> list[str | Secret]:
    match auth:
        case AccessKey():
            return [
                "--access-key-identity",
                auth.access_key_id,
                "--secret-id",
                auth.secret_access_key,
            ]
        case NamedProfile():
            return ["--profile", auth.profile_name]
        case NativeIdentity(identity=identity):
            return ["--auth-native", identity]
        case DefaultCredentials():
            return ["--auth-default-chain"]


def _account_args(
    login: AccessKeyLogin | NativeIdentity | NamedProfile | DefaultCredentials,
) -> list[str]:
    accounts = login.accounts[1]
    match accounts:
        case SingleAccount():
            if accounts.assume_role is None:
                return []
            role = accounts.assume_role.role
            args = []
        case AccountList(role=role):
            args = [*("--account", account_id) for account_id in accounts.account_ids]
        case OrganizationAccounts(role=role):
            args = ["--organization"]
            if not accounts.exclude_management_account:
                args.append("--include-management-account")
            args += [
                *("--exclude-account", account_id) for account_id in accounts.excluded_account_ids
            ]
            if list_role := accounts.account_list_role:
                args += ["--account-list-role-arn", list_role.arn]
                if list_role.external_id:
                    args += ["--account-list-external-id", list_role.external_id]
        case _:
            assert_never(accounts)
    args += ["--spoke-role-name", role.name]
    if role.external_id:
        args += ["--spoke-external-id", role.external_id]
    return args


def _proxy_args(details: ProxyDetails) -> list[str]:
    args = []
    match details.proxy:
        case URLProxy(url=url):
            args += ["--proxy", url]
        case EnvProxy():
            args += ["--proxy", "FROM_ENVIRONMENT"]
        case NoProxy():
            args += ["--proxy", "NO_PROXY"]
        case None:
            pass
    if details.proxy_credential_process:
        args.append("--proxy-credential-process")
    return args


def _tag_args(tags: Sequence[Tag], prefix: str) -> list[str]:
    # The agent pairs the n-th key with the n-th value, so the key is repeated for every value.
    return [
        *(f"--{prefix}-tag-key", tag.key, f"--{prefix}-tag-value", value)
        for tag in tags
        for value in tag.values
    ]


def _service_args(formspec_name: str, selection: ServiceSelection, is_global: bool) -> list[str]:
    kind, options = selection
    if options is None:
        return []

    service = _service_from_formspec_name(formspec_name)
    args = ["--global-service" if is_global else "--service", service]
    if options.limits:
        args.append(f"--{service}-limits")
    if kind == "names":
        name_option = (
            "--cloudwatch-alarm" if service == "cloudwatch_alarms" else f"--{service}-name"
        )
        args += [*(name_option, name) for name in options.names]
    if kind == "tags":
        args += _tag_args(options.tags, service)
    if service == "s3" and options.requests:
        args.append("--s3-requests")
    if service == "wafv2" and options.cloudfront:
        args.append("--wafv2-cloudfront")
    if service == "cloudfront":
        args += ["--cloudfront-host-assignment", options.host_assignment]
    return args


def _import_tags_args(import_tags: tuple[str, str | None]) -> list[str]:
    kind, pattern = import_tags
    if kind == "filter_tags" and pattern is not None:
        return ["--import-matching-tags-as-labels", pattern]
    if kind == "ignore_tags":
        return ["--ignore-all-tags"]
    return []


def _piggyback_naming_args(naming: PiggybackNamingConvention) -> list[str]:
    args = []

    # EC2
    match naming.ec2:
        case ("aws_tag", TagNaming(key=key, add_instance_id=add_instance_id)):
            args += ["--ec2-piggyback-name-tag", key] + (
                ["--ec2-piggyback-name-tag-add-instance-id"] if add_instance_id else []
            )
        case (convention, _):
            args += ["--piggyback-naming-convention", convention]

    # Everything else
    match naming.non_ec2:
        case ("disabled", _):
            args += ["--non-ec2-piggyback-template", "name"]
        case ("enabled", selection):
            args += ["--non-ec2-piggyback-template", selection.template]

    return args


def aws_arguments(params: AwsParams, host_config: HostConfig) -> Iterable[SpecialAgentCommand]:
    args = _auth_args(params.auth[1])
    args += _account_args(params.auth[1])
    if params.proxy_details:
        args += _proxy_args(params.proxy_details)
    if params.global_service_region != "default":
        args += [
            "--global-service-region",
            _region_from_formspec_name(params.global_service_region),
        ]
    for region in params.regions:
        args += ["--region", _region_from_formspec_name(region)]
    for name, selection in params.global_services.items():
        args += _service_args(name, selection, is_global=True)
    for name, selection in params.regional_services.items():
        args += _service_args(name, selection, is_global=False)
    args += _tag_args(params.overall_tags, "overall")
    args += _import_tags_args(params.import_tags)
    args += ["--hostname", host_config.name]
    args += _piggyback_naming_args(params.piggyback_naming_convention)
    if params.connection_test:
        args.append("--connection-test")
    yield SpecialAgentCommand(command_arguments=args)


special_agent_aws_v2 = SpecialAgentConfig(
    name="aws_v2",
    parameter_parser=AwsParams.model_validate,
    commands_function=aws_arguments,
)
