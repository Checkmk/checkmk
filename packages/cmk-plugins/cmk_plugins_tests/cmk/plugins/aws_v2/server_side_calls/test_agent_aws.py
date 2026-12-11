#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence

import pytest

from cmk.plugins.aws_v2.server_side_calls.agent_aws import special_agent_aws_v2
from cmk.plugins.aws_v2.special_agent.agent_aws_v2 import parse_arguments
from cmk.server_side_calls.v1 import EnvProxy, HostConfig, NoProxy, Secret, URLProxy

_MINIMAL_PARAMS: Mapping[str, object] = {
    "auth": ("native", {"identity": "instance"}),
    "piggyback_naming_convention": {
        "ec2": ("ip_region_instance", None),
        "non_ec2": ("disabled", None),
    },
}

_AUTH_ARGS = ["--auth-native", "instance"]

_HOST_ARGS = [
    "--hostname",
    "testhost",
    "--piggyback-naming-convention",
    "ip_region_instance",
    "--non-ec2-piggyback-template",
    "name",
]


def _arguments(**params: object) -> Sequence[str | Secret]:
    (command,) = special_agent_aws_v2({**_MINIMAL_PARAMS, **params}, HostConfig(name="testhost"))
    return command.command_arguments


def test_access_key_is_passed_as_secret() -> None:
    arguments = _arguments(
        auth=("access_key", {"access_key_id": "my_key_id", "secret_access_key": Secret(0)})
    )

    assert arguments == [
        "--access-key-identity",
        "my_key_id",
        "--secret-id",
        Secret(0),
        *_HOST_ARGS,
    ]


def test_named_profile_is_passed() -> None:
    arguments = _arguments(auth=("profile", {"profile_name": "checkmk"}))

    assert arguments == ["--profile", "checkmk", *_HOST_ARGS]


def test_default_sdk_credentials_are_passed() -> None:
    assert _arguments(auth=("default_sdk", {})) == ["--auth-default-chain", *_HOST_ARGS]


def test_native_identity_is_passed() -> None:
    assert _arguments(auth=("native", {"identity": "workload"})) == [
        "--auth-native",
        "workload",
        *_HOST_ARGS,
    ]


@pytest.mark.parametrize(
    ("proxy", "expected"),
    [
        pytest.param(
            URLProxy(url="http://proxy.example.com:3128"),
            "http://proxy.example.com:3128",
            id="url",
        ),
        pytest.param(EnvProxy(), "FROM_ENVIRONMENT", id="environment"),
        pytest.param(NoProxy(), "NO_PROXY", id="no proxy"),
    ],
)
def test_proxy_is_passed(proxy: URLProxy | EnvProxy | NoProxy, expected: str) -> None:
    arguments = _arguments(proxy_details={"proxy": proxy})

    assert arguments == [*_AUTH_ARGS, "--proxy", expected, *_HOST_ARGS]


def test_proxy_for_credential_process_is_requested() -> None:
    arguments = _arguments(
        proxy_details={
            "proxy": URLProxy(url="http://proxy.example.com:3128"),
            "proxy_credential_process": True,
        }
    )

    assert arguments == [
        *_AUTH_ARGS,
        "--proxy",
        "http://proxy.example.com:3128",
        "--proxy-credential-process",
        *_HOST_ARGS,
    ]


def test_regions_are_passed_with_their_aws_ids() -> None:
    arguments = _arguments(
        global_service_region="us_gov_west_1", regions=["eu_central_1", "us_east_1"]
    )

    assert arguments == [
        *_AUTH_ARGS,
        "--global-service-region",
        "us-gov-west-1",
        "--region",
        "eu-central-1",
        "--region",
        "us-east-1",
        *_HOST_ARGS,
    ]


def test_service_that_is_not_monitored_is_not_passed() -> None:
    assert _arguments(regional_services={"ec2": ("none", None)}) == [*_AUTH_ARGS, *_HOST_ARGS]


def test_global_service_is_passed_as_global_service() -> None:
    assert _arguments(global_services={"ce": ("all", {})}) == [
        *_AUTH_ARGS,
        "--global-service",
        "ce",
        *_HOST_ARGS,
    ]


def test_service_limits_are_requested() -> None:
    assert _arguments(regional_services={"ec2": ("all", {"limits": True})}) == [
        *_AUTH_ARGS,
        "--service",
        "ec2",
        "--ec2-limits",
        *_HOST_ARGS,
    ]


def test_service_is_restricted_to_the_given_names() -> None:
    arguments = _arguments(regional_services={"ebs": ("names", {"names": ["vol1", "vol2"]})})

    assert arguments == [
        *_AUTH_ARGS,
        "--service",
        "ebs",
        "--ebs-name",
        "vol1",
        "--ebs-name",
        "vol2",
        *_HOST_ARGS,
    ]


def test_tag_key_is_repeated_for_every_tag_value() -> None:
    arguments = _arguments(
        regional_services={"s3": ("tags", {"tags": [{"key": "env", "values": ["prod", "dev"]}]})}
    )

    assert arguments == [
        *_AUTH_ARGS,
        "--service",
        "s3",
        "--s3-tag-key",
        "env",
        "--s3-tag-value",
        "prod",
        "--s3-tag-key",
        "env",
        "--s3-tag-value",
        "dev",
        *_HOST_ARGS,
    ]


def test_cloudwatch_alarms_are_restricted_by_alarm_name() -> None:
    arguments = _arguments(
        regional_services={"cloudwatch_alarms": ("names", {"names": ["my_alarm"]})}
    )

    assert arguments == [
        *_AUTH_ARGS,
        "--service",
        "cloudwatch_alarms",
        "--cloudwatch-alarm",
        "my_alarm",
        *_HOST_ARGS,
    ]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param({"regional_services": {"s3": ("all", {"requests": True})}}, ["--service", "s3", "--s3-requests"], id="S3 request metrics"),
        pytest.param({"regional_services": {"wafv2": ("all", {"cloudfront": True})}}, ["--service", "wafv2", "--wafv2-cloudfront"], id="CloudFront WAFs"),
        pytest.param({"global_services": {"cloudfront": ("all", {"host_assignment": "domain_host"})}}, ["--global-service", "cloudfront", "--cloudfront-host-assignment", "domain_host"], id="CloudFront host assignment"),
        pytest.param({"global_services": {"cloudfront": ("all", {"host_assignment": "distribution_host"})}}, ["--global-service", "cloudfront", "--cloudfront-host-assignment", "distribution_host"], id="CloudFront distribution host"),
    ],
)  # fmt: skip
def test_service_specific_option_is_passed(
    params: Mapping[str, object], expected: Sequence[str]
) -> None:
    assert _arguments(**params) == [*_AUTH_ARGS, *expected, *_HOST_ARGS]


def test_overall_tags_are_passed() -> None:
    arguments = _arguments(overall_tags=[{"key": "team", "values": ["cloud"]}])

    assert arguments == [
        *_AUTH_ARGS,
        "--overall-tag-key",
        "team",
        "--overall-tag-value",
        "cloud",
        *_HOST_ARGS,
    ]


@pytest.mark.parametrize(
    ("import_tags", "expected"),
    [
        pytest.param(("all_tags", None), [], id="import all tags"),
        pytest.param(("filter_tags", "^cmk"), ["--import-matching-tags-as-labels", "^cmk"], id="import matching tags"),
        pytest.param(("ignore_tags", None), ["--ignore-all-tags"], id="import no tags"),
    ],
)  # fmt: skip
def test_tag_import_follows_the_rule(
    import_tags: tuple[str, str | None], expected: Sequence[str]
) -> None:
    assert _arguments(import_tags=import_tags) == [*_AUTH_ARGS, *expected, *_HOST_ARGS]


@pytest.mark.parametrize(
    ("naming", "expected"),
    [
        pytest.param(
            ("private_dns_name", None),
            ["--piggyback-naming-convention", "private_dns_name"],
            id="private dns name -> naming convention",
        ),
        pytest.param(
            ("aws_tag", {"key": "Owner", "add_instance_id": False}),
            ["--ec2-piggyback-name-tag", "Owner"],
            id="aws tag -> name tag with the key",
        ),
        pytest.param(
            ("aws_tag", {"key": "Owner", "add_instance_id": True}),
            ["--ec2-piggyback-name-tag", "Owner", "--ec2-piggyback-name-tag-add-instance-id"],
            id="aws tag with instance id -> name tag and add instance id",
        ),
    ],
)
def test_ec2_host_naming_follows_the_rule(
    naming: tuple[str, object], expected: Sequence[str]
) -> None:
    assert _arguments(
        piggyback_naming_convention={"ec2": naming, "non_ec2": ("disabled", None)}
    ) == [
        *_AUTH_ARGS,
        "--hostname",
        "testhost",
        *expected,
        "--non-ec2-piggyback-template",
        "name",
    ]


@pytest.mark.parametrize(
    "non_ec2, expected",
    [
        (("disabled", None), "name"),
        (("enabled", {"template": "short"}), "short"),
        (("enabled", {"template": "long"}), "long"),
    ],
)
def test_non_ec2_naming_follows_the_rule(non_ec2: tuple[str, object], expected: str) -> None:
    assert _arguments(
        piggyback_naming_convention={"ec2": ("ip_region_instance", None), "non_ec2": non_ec2}
    )[-2:] == ["--non-ec2-piggyback-template", expected]


def test_connection_test_is_requested() -> None:
    assert _arguments(connection_test=True) == [*_AUTH_ARGS, *_HOST_ARGS, "--connection-test"]


def test_agent_accepts_the_arguments_of_every_option() -> None:
    arguments = _arguments(
        auth=(
            "access_key",
            {
                "access_key_id": "my_key_id",
                "secret_access_key": Secret(0),
                "accounts": (
                    "organization",
                    {
                        "role": {"name": "CheckmkMonitoring", "external_id": "my_id"},
                        "excluded_account_ids": ["333333333333"],
                        "account_list_role": {
                            "arn": "arn:aws:iam::888888888888:role/List",
                            "external_id": "my_list_id",
                        },
                    },
                ),
            },
        ),
        proxy_details={
            "proxy_host": "proxy.example.com",
            "proxy_port": 3128,
            "proxy_user": "my_user",
            "proxy_password": Secret(1),
        },
        global_service_region="us_gov_west_1",
        regions=["eu_central_1"],
        global_services={
            "ce": ("all", {}),
            "cloudfront": (
                "tags",
                {"tags": [{"key": "env", "values": ["prod"]}], "host_assignment": "domain_host"},
            ),
        },
        regional_services={
            "s3": ("all", {"limits": True, "requests": True}),
            "wafv2": ("all", {"cloudfront": True}),
            "aws_lambda": ("names", {"names": ["my_function"]}),
            "cloudwatch_alarms": ("names", {"names": ["my_alarm"]}),
        },
        overall_tags=[{"key": "team", "values": ["cloud"]}],
        import_tags=("filter_tags", "^cmk"),
        piggyback_naming_convention={
            "ec2": ("aws_tag", {"key": "Name", "add_instance_id": True}),
            "non_ec2": ("disabled", None),
        },
        connection_test=True,
    )
    # The backend replaces every secret with a reference to the password store.
    command_line = [
        arg if isinstance(arg, str) else "password_store_reference" for arg in arguments
    ]

    parsed = parse_arguments(command_line)

    assert (parsed.global_services, parsed.services) == (
        ["ce", "cloudfront"],
        ["s3", "wafv2", "lambda", "cloudwatch_alarms"],
    )


_ACCOUNT_LIST = (
    "list",
    {
        "account_ids": ["333333333333", "444444444444"],
        "role": {"name": "CheckmkMonitoring", "external_id": "tenant-42"},
    },
)


def test_single_account_adds_no_account_options() -> None:
    assert (
        _arguments(auth=("native", {"identity": "instance", "accounts": ("single", {})}))
        == _arguments()
    )


def test_single_account_role_is_passed_without_accounts() -> None:
    role = {"name": "CheckmkMonitoring", "external_id": "tenant-42"}

    assert _arguments(
        auth=(
            "native",
            {"identity": "instance", "accounts": ("single", {"assume_role": {"role": role}})},
        )
    ) == [
        *_AUTH_ARGS,
        "--spoke-role-name",
        "CheckmkMonitoring",
        "--spoke-external-id",
        "tenant-42",
        *_HOST_ARGS,
    ]


def test_account_list_is_passed_with_role_name_and_external_id() -> None:
    assert _arguments(auth=("native", {"identity": "instance", "accounts": _ACCOUNT_LIST})) == [
        *_AUTH_ARGS,
        "--account",
        "333333333333",
        "--account",
        "444444444444",
        "--spoke-role-name",
        "CheckmkMonitoring",
        "--spoke-external-id",
        "tenant-42",
        *_HOST_ARGS,
    ]


def test_account_list_without_external_id_omits_it() -> None:
    accounts = ("list", {"account_ids": ["333333333333"], "role": {"name": "CheckmkMonitoring"}})

    assert "--spoke-external-id" not in _arguments(
        auth=("native", {"identity": "instance", "accounts": accounts})
    )


def test_access_key_carries_the_account_list() -> None:
    arguments = _arguments(
        auth=(
            "access_key",
            {
                "access_key_id": "my_key_id",
                "secret_access_key": Secret(0),
                "accounts": _ACCOUNT_LIST,
            },
        )
    )
    command_line = [
        arg if isinstance(arg, str) else "password_store_reference" for arg in arguments
    ]

    parsed = parse_arguments(command_line)

    assert (parsed.accounts, parsed.spoke_role_name, parsed.spoke_external_id) == (
        ["333333333333", "444444444444"],
        "CheckmkMonitoring",
        "tenant-42",
    )


def test_named_profile_carries_the_account_list() -> None:
    arguments = _arguments(auth=("profile", {"profile_name": "checkmk", "accounts": _ACCOUNT_LIST}))

    parsed = parse_arguments([arg for arg in arguments if isinstance(arg, str)])

    assert (parsed.profile, parsed.accounts) == ("checkmk", ["333333333333", "444444444444"])


_ORGANIZATION = (
    "organization",
    {
        "role": {"name": "CheckmkMonitoring", "external_id": "tenant-42"},
        "exclude_management_account": False,
        "excluded_account_ids": ["333333333333", "444444444444"],
        "account_list_role": {
            "arn": "arn:aws:iam::888888888888:role/CheckmkAccountList",
            "external_id": "org-7",
        },
    },
)


def test_organization_is_passed_with_its_options() -> None:
    assert _arguments(auth=("native", {"identity": "instance", "accounts": _ORGANIZATION})) == [
        *_AUTH_ARGS,
        "--organization",
        "--include-management-account",
        "--exclude-account",
        "333333333333",
        "--exclude-account",
        "444444444444",
        "--account-list-role-arn",
        "arn:aws:iam::888888888888:role/CheckmkAccountList",
        "--account-list-external-id",
        "org-7",
        "--spoke-role-name",
        "CheckmkMonitoring",
        "--spoke-external-id",
        "tenant-42",
        *_HOST_ARGS,
    ]


def test_organization_without_options_passes_only_the_role_name() -> None:
    accounts = ("organization", {"role": {"name": "CheckmkMonitoring"}})

    assert _arguments(auth=("native", {"identity": "instance", "accounts": accounts})) == [
        *_AUTH_ARGS,
        "--organization",
        "--spoke-role-name",
        "CheckmkMonitoring",
        *_HOST_ARGS,
    ]


def test_agent_accepts_the_organization_options() -> None:
    parsed = parse_arguments(
        [
            str(arg)
            for arg in _arguments(
                auth=("native", {"identity": "instance", "accounts": _ORGANIZATION})
            )
        ]
    )

    assert (
        parsed.organization,
        parsed.excluded_accounts,
        parsed.account_list_role_arn,
        parsed.account_list_external_id,
        parsed.spoke_external_id,
    ) == (
        True,
        ["333333333333", "444444444444"],
        "arn:aws:iam::888888888888:role/CheckmkAccountList",
        "org-7",
        "tenant-42",
    )
