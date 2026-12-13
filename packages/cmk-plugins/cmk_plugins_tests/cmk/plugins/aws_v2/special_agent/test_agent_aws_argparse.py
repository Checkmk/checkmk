#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from cmk.plugins.aws_v2.special_agent.agent_aws_v2 import (
    configure_aws,
    PARALLEL_JOBS,
    parse_arguments,
)
from cmk.plugins.aws_v2.special_agent.config import (
    NamingConvention,
    TagNaming,
    TagsImportPatternOption,
)

# These have to always exist, so just set them here
REQUIRED_ARGS = [
    "--hostname",
    "foo",
    "--piggyback-naming-convention",
    "ip_region_instance",
    "--auth-native",
    "instance",
]


@pytest.mark.parametrize(
    "args, expected",
    [
        (
            REQUIRED_ARGS,
            {
                "hostname": "foo",
                "piggyback_naming_convention": NamingConvention.ip_region_instance,
                "tag_key_pattern": TagsImportPatternOption.import_all,
            },
        ),
        (
            REQUIRED_ARGS
            + [
                "--region",
                "af-south-1",
                "--region",
                "ap-east-1",
                "--region",
                "us-west-2",
                "--wafv2-cloudfront",
            ],
            {
                "hostname": "foo",
                "piggyback_naming_convention": NamingConvention.ip_region_instance,
                "tag_key_pattern": TagsImportPatternOption.import_all,
                "regions": ["af-south-1", "ap-east-1", "us-west-2"],
                "wafv2_cloudfront": True,
            },
        ),
        (
            REQUIRED_ARGS
            + [
                "--region",
                "af-south-1",
                "--region",
                "ap-east-1",
                "--global-service",
                "ce",
                "--global-service",
                "cloudfront",
                "--service",
                "ebs",
                "--service",
                "s3",
                "--wafv2-cloudfront",
                "--cloudwatch-alarm",
                "alarm1",
                "--cloudwatch-alarm",
                "well-thats-quite-alarming",
                "--overall-tag-key",
                "ohno",
                "--overall-tag-value",
                "mehr",
                "--overall-tag-value",
                "Werte",
                "--overall-tag-value",
                "auch",
                "--overall-tag-value",
                "auf",
                "--overall-tag-value",
                "Deutsch!",
                "--s3-name",
                "no",
                "--s3-name",
                "nargs",
                "--s3-limits",
            ],
            {
                "hostname": "foo",
                "piggyback_naming_convention": NamingConvention.ip_region_instance,
                "tag_key_pattern": TagsImportPatternOption.import_all,
                "regions": ["af-south-1", "ap-east-1"],
                "global_services": ["ce", "cloudfront"],
                "services": ["ebs", "s3"],
                "wafv2_cloudfront": True,
                "cloudwatch_alarms": ["alarm1", "well-thats-quite-alarming"],
                "overall_tag_keys": ["ohno"],
                "overall_tag_values": [
                    "mehr",
                    "Werte",
                    "auch",
                    "auf",
                    "Deutsch!",
                ],
                "s3_names": ["no", "nargs"],
                "s3_limits": True,
            },
        ),
    ],
)
def test_parse_arguments(args: Sequence[str], expected: Mapping[str, Any]) -> None:  # type: ignore[misc]
    ns = parse_arguments(args)
    for prop, value in expected.items():
        assert getattr(ns, prop) == value


@pytest.mark.parametrize(
    ("naming_args", "expected"),
    [
        pytest.param(
            ["--piggyback-naming-convention", "private_dns_name"],
            NamingConvention.private_dns_name,
            id="naming convention -> that convention",
        ),
        pytest.param(
            ["--ec2-piggyback-name-tag", "Name"],
            TagNaming("Name"),
            id="name tag -> tag naming with that key",
        ),
        pytest.param(
            ["--ec2-piggyback-name-tag", "Name", "--ec2-piggyback-name-tag-add-instance-id"],
            TagNaming("Name", add_instance_id=True),
            id="name tag and add instance id -> tag naming with the instance id",
        ),
    ],
)
def test_ec2_host_naming_follows_the_arguments(
    naming_args: Sequence[str], expected: NamingConvention | TagNaming
) -> None:
    config = configure_aws(
        parse_arguments(["--hostname", "foo", "--auth-native", "instance", *naming_args])
    )

    assert config.host_naming.ec2 == expected


def test_name_tag_together_with_naming_convention_is_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--ec2-piggyback-name-tag", "Name"])


def test_add_instance_id_without_name_tag_is_rejected(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--ec2-piggyback-name-tag-add-instance-id"])

    assert (
        "--ec2-piggyback-name-tag-add-instance-id requires --ec2-piggyback-name-tag"
        in capsys.readouterr().err
    )


def test_arguments_without_login_are_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        parse_arguments(
            ["--hostname", "foo", "--piggyback-naming-convention", "ip_region_instance"]
        )

    assert "No authentication method given" in capsys.readouterr().err


def test_access_key_without_secret_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--access-key-identity", "AKIAEXAMPLE"])

    assert "--access-key-identity requires --secret or --secret-id" in capsys.readouterr().err


@pytest.mark.parametrize(
    "secret_args",
    [
        pytest.param(["--secret", "secret"], id="secret"),
        pytest.param(["--secret-id", "password_store_id"], id="secret id"),
    ],
)
def test_access_key_with_secret_is_accepted(secret_args: Sequence[str]) -> None:
    args = parse_arguments([*REQUIRED_ARGS, "--access-key-identity", "AKIAEXAMPLE", *secret_args])

    assert args.access_key_identity == "AKIAEXAMPLE"


ACCOUNT_ARGS = [
    *REQUIRED_ARGS,
    "--account",
    "333333333333",
    "--account",
    "444444444444",
    "--spoke-role-name",
    "CheckmkMonitoring",
]


def test_account_options_are_parsed() -> None:
    args = parse_arguments([*ACCOUNT_ARGS, "--spoke-external-id", "tenant-42"])

    assert (args.accounts, args.spoke_role_name, args.spoke_external_id) == (
        ["333333333333", "444444444444"],
        "CheckmkMonitoring",
        "tenant-42",
    )


def test_account_without_spoke_role_name_is_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--account", "333333333333"])


def test_spoke_external_id_without_role_name_is_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--spoke-external-id", "tenant-42"])


ORGANIZATION_ARGS = [*REQUIRED_ARGS, "--organization", "--spoke-role-name", "CheckmkMonitoring"]


def test_organization_options_are_parsed() -> None:
    args = parse_arguments(
        [
            *ORGANIZATION_ARGS,
            "--exclude-account",
            "333333333333",
            "--account-list-role-arn",
            "arn:aws:iam::888888888888:role/CheckmkAccountList",
        ]
    )

    assert (args.organization, args.excluded_accounts, args.account_list_role_arn) == (
        True,
        ["333333333333"],
        "arn:aws:iam::888888888888:role/CheckmkAccountList",
    )


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([*REQUIRED_ARGS, "--organization"], id="without role name"),
        pytest.param([*ORGANIZATION_ARGS, "--account", "333333333333"], id="with account"),
        pytest.param(
            [*ACCOUNT_ARGS, "--exclude-account", "333333333333"], id="exclusion without it"
        ),
        pytest.param(
            [*ACCOUNT_ARGS, "--account-list-role-arn", "arn:aws:iam::1:role/List"],
            id="list role without it",
        ),
        pytest.param(
            [*ORGANIZATION_ARGS, "--account-list-external-id", "org-7"],
            id="list role external ID without list role",
        ),
    ],
)
def test_wrong_organization_options_are_rejected(args: Sequence[str]) -> None:
    with pytest.raises(SystemExit):
        parse_arguments(args)


def test_parallel_jobs_default_to_the_constant() -> None:
    assert parse_arguments(REQUIRED_ARGS).parallel_jobs == PARALLEL_JOBS


def test_parallel_jobs_below_one_are_rejected() -> None:
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--parallel-jobs", "0"])


def test_invalid_proxy_url_is_rejected_and_not_echoed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    Ensure invalid proxy URL is not echoed, it might contain proxy credentials.
    """
    with pytest.raises(SystemExit):
        parse_arguments([*REQUIRED_ARGS, "--proxy", "http://theuser:invalid/with-slash@localhost"])

    err = capsys.readouterr().err
    assert "--proxy URL did not parse" in err
    assert "invalid" not in err
    assert "slash" not in err
    assert "localhost" not in err
    assert "theuser" not in err
