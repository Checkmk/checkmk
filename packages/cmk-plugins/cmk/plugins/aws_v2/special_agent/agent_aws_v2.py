#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"

"""agent_aws_v2

Checkmk special agent for monitoring Amazon Web Services (AWS).
"""

import argparse
import io
import logging
import os
import sys
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from typing import NamedTuple

import boto3
import botocore
from urllib3.exceptions import LocationParseError
from urllib3.util import parse_url

from cmk.password_store.v1 import parser_add_secret_option, resolve_secret_option
from cmk.plugins.aws_v2.constants import AWS_REGIONS
from cmk.server_side_programs.v1 import configure_logging, report_agent_crashes, vcrtrace

from .agent_info import AgentInfoRow, write_agent_info
from .api_calls import API_CALLS
from .config import (
    AGENT,
    AwsAccessError,
    AWSConfig,
    CloudFrontHostAssignment,
    LOGGER,
    NamingConvention,
    NonEC2PiggybackTemplate,
    TagNaming,
    TagsImportPatternOption,
)
from .credentials import (
    AccessKey,
    AccountListStore,
    AwsAccount,
    AwsCredentials,
    CLIENT_LOCK,
    DefaultCredentials,
    HubCredentials,
    NamedProfile,
    NativeIdentity,
    Organization,
    OwnAccount,
    redact_credentials,
    role_session_name,
    SpokeAccounts,
    VCR_FILTER_HEADERS,
    VCR_FILTER_POST_DATA_PARAMETERS,
)
from .job_pool import JobPool
from .runner import AWSSectionsGeneric, AWSSectionsUSEast
from .sections.s3 import ResultDistributorS3Limits

__version__ = "3.0.0-beta.1"

# How many account regions the agent queries at the same time.
PARALLEL_JOBS = 8


ACCESS_KEY_SECRET_OPTION = "secret"


#   ---result distributor---------------------------------------------------


#   ---sections/colleagues--------------------------------------------------


# Interval between 'Start' and 'End' must be a DateInterval. 'End' is exclusive.
# Example:
# 2017-01-01 - 2017-05-01; cost and usage data is retrieved from 2017-01-01 up
# to and including 2017-04-30 but not including 2017-05-01.
# The GetCostAndUsage operation supports DAILY | MONTHLY | HOURLY granularities.
# The GetReservationUtilization operation supports only DAILY and MONTHLY granularities.


# EBS are attached to EC2 instances. Thus we put the content to related EC2
# instance as piggyback host.


# SNS is a messaging service that follows the event-producers -> topics -> subscriptions model
# producers and topics have a many-to-many-relationship.
# topics and subscriptions also have a many-to-many-relationship.
# It therefore makes sense to monitor Subscriptions, Topics, and Producers as the three central
# building blocks of AWS SNS. Subscriptions and Topics have specific limits per account so they
# are handled in the limits section. For producers it is more important to look at what exactly
# they are producing, so the cloudwatch section monitors detailed metrics about incoming traffic.


class AWSServiceAttributes(NamedTuple):
    key: str
    title: str
    global_service: bool
    filter_by_names: bool
    filter_by_tags: bool
    limits: bool


AWS_SERVICES = [
    AWSServiceAttributes(
        key="ce",
        title="Costs and usage",
        global_service=True,
        filter_by_names=False,
        filter_by_tags=False,
        limits=False,
    ),
    AWSServiceAttributes(
        key="ec2",
        title="Elastic Compute Cloud (EC2)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="ebs",
        title="Elastic Block Storage (EBS)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="s3",
        title="Simple Storage Service (S3)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="glacier",
        title="Simple Storage Service Glacier (Glacier)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="elb",
        title="Classic Load Balancing (ELB)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="elbv2",
        title="Application and Network Load Balancing (ELBv2)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="rds",
        title="Relational Database Service (RDS)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="cloudwatch_alarms",
        title="CloudWatch Alarms",
        global_service=False,
        filter_by_names=False,
        filter_by_tags=False,
        limits=True,
    ),
    AWSServiceAttributes(
        key="dynamodb",
        title="DynamoDB",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="wafv2",
        title="Web Application Firewall (WAFV2)",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="lambda",
        title="Lambda",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="route53",
        title="Route53",
        global_service=True,
        filter_by_names=True,
        filter_by_tags=True,
        limits=False,
    ),
    AWSServiceAttributes(
        key="sns",
        title="SNS",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="cloudfront",
        title="CloudFront",
        global_service=True,
        filter_by_names=True,
        filter_by_tags=True,
        limits=False,
    ),
    AWSServiceAttributes(
        key="ecs",
        title="ECS",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
    AWSServiceAttributes(
        key="elasticache",
        title="ElastiCache",
        global_service=False,
        filter_by_names=True,
        filter_by_tags=True,
        limits=True,
    ),
]


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    prog, description = __doc__.split("\n\n", maxsplit=1)
    parser = argparse.ArgumentParser(
        prog=prog, description=description, formatter_class=argparse.RawTextHelpFormatter
    )

    parser.add_argument("--debug", action="store_true", help="Raise Python exceptions.")
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help=(
            "Log to stderr. Repeat for more detail: -v warnings and errors,"
            " -vv also info messages, -vvv also debug output, including boto3 and botocore."
        ),
    )
    parser.add_argument(
        "--vcrtrace",
        action=vcrtrace(
            filter_headers=VCR_FILTER_HEADERS,
            filter_post_data_parameters=VCR_FILTER_POST_DATA_PARAMETERS,
            filter_response_body=redact_credentials,
        ),
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Execute all sections without reading cached data. The fresh data replaces the cached data.",
    )
    parser.add_argument(
        "--access-key-identity",
        required=False,
        help="The AWS identity of your AWS account access key",
    )
    parser_add_secret_option(
        parser,
        long=f"--{ACCESS_KEY_SECRET_OPTION}",
        required=False,
        help="The secret AWS access key for your AWS account.",
    )
    parser.add_argument(
        "--profile",
        help="Log in with this named profile, defined in ~/.aws/config",
    )
    parser.add_argument(
        "--auth-native",
        choices=["instance", "workload"],
        help="Log in with the AWS-native identity of the instance (IMDS) or of the workload"
        " (EKS pod identity, IRSA, ECS task role). Neither falls back to the other.",
    )
    parser.add_argument(
        "--auth-default-chain",
        action="store_true",
        help="Log in with the default credential chain of the AWS SDK: environment variables,"
        " the ~/.aws files, then the identity of the instance or workload.",
    )
    parser.add_argument(
        "--proxy",
        type=str,
        default="FROM_ENVIRONMENT",
        help="The proxy server to use to connect to the AWS API and, if "
        "--proxy-credential-process is given, the configured credential_process in the AWS config "
        "profile. If not set, the environment settings will be used.",
    )
    parser.add_argument(
        "--proxy-credential-process",
        action="store_true",
        help="Set HTTPS_PROXY to the proxy for a credential_process of the AWS config profile.",
    )
    parser.add_argument(
        "--global-service-region",
        help="Set this to your region when you are in 'us-gov-*' or 'cn-*' regions.",
        default="us-east-1",
    )
    # Each of these decides which accounts the run monitors.
    account_modes = parser.add_mutually_exclusive_group()
    account_modes.add_argument(
        "--account",
        dest="accounts",
        action="append",
        help="Monitor this account ID instead of the account of the credentials. Repeat it for"
        " several accounts. The agent assumes the role --spoke-role-name in each of them.",
    )
    account_modes.add_argument(
        "--organization",
        action="store_true",
        help="Monitor every active account of the organization, found by ListAccounts on every"
        " run. The agent assumes the role --spoke-role-name in each of them.",
    )
    parser.add_argument(
        "--exclude-account",
        dest="excluded_accounts",
        action="append",
        help="Do not monitor this account of the --organization. Repeat it for several accounts.",
    )
    parser.add_argument(
        "--include-management-account",
        action="store_true",
        help="Also monitor the management account of the --organization. Without it, the agent"
        " skips it.",
    )
    parser.add_argument(
        "--account-list-role-arn",
        help="Assume this role in the management account to list the accounts of the"
        " --organization. Without it, the credentials list them themselves.",
    )
    parser.add_argument(
        "--account-list-external-id",
        help="The external ID of the --account-list-role-arn role. Without it, the agent sends"
        " no external ID to that role.",
    )
    parser.add_argument(
        "--spoke-role-name",
        help="The name of the role to assume in every monitored account. A role with a path"
        " gets the path in front, for example monitoring/CheckmkMonitoring. Without --account"
        " or --organization, the agent assumes it in the account of the login.",
    )
    parser.add_argument(
        "--spoke-external-id",
        help="The external ID of the --spoke-role-name role. The agent does not send it to the"
        " --account-list-role-arn role.",
    )
    parser.add_argument(
        "--region",
        dest="regions",
        action="append",
        default=[],
        help="Regions to use:\n%s" % "\n".join(["%-15s %s" % e for e in AWS_REGIONS]),
    )
    parser.add_argument(
        "--global-service",
        dest="global_services",
        action="append",
        help="Global services to monitor:\n%s"
        % "\n".join(["%-15s %s" % (e.key, e.title) for e in AWS_SERVICES if e.global_service]),
    )
    parser.add_argument(
        "--service",
        dest="services",
        action="append",
        help="Services per region to monitor:\n%s"
        % "\n".join(["%-15s %s" % (e.key, e.title) for e in AWS_SERVICES if not e.global_service]),
    )
    parser.add_argument(
        "--s3-requests",
        action="store_true",
        help="You have to enable requests metrics in AWS/S3 console. This is a paid feature.",
    )
    parser.add_argument(
        "--cloudwatch-alarm",
        dest="cloudwatch_alarms",
        action="append",
    )
    parser.add_argument(
        "--overall-tag-key",
        dest="overall_tag_keys",
        action="append",
        help="Overall tag key",
    )
    parser.add_argument(
        "--overall-tag-value",
        dest="overall_tag_values",
        action="append",
        help="Overall tag values",
    )
    parser.add_argument(
        "--wafv2-cloudfront",
        action="store_true",
        help="Also monitor global WAFs in front of CloudFront resources.",
    )
    parser.add_argument(
        "--cloudfront-host-assignment",
        type=CloudFrontHostAssignment,
        default=CloudFrontHostAssignment.account,
        help="Assign CloudFront services to the AWS host, to the origin domain host or to a host"
        " per distribution",
    )
    parser.add_argument("--hostname", required=True)
    group_piggyback_naming = parser.add_mutually_exclusive_group(required=True)
    group_piggyback_naming.add_argument(
        "--piggyback-naming-convention",
        type=NamingConvention,
        help="For each running EC2 instance a piggyback host is created. This option changes the "
        "naming of these hosts. Note, that not every host name is pingable. Moreover, "
        "changes in the piggyback name will cause the piggyback host to be reset. "
        "If you choose `ip_region_instance`, then the name includes the private IP "
        "address, the region and the instance ID: {Private IPv4 address}-{region}-{Instance ID}. ",
    )
    group_piggyback_naming.add_argument(
        "--ec2-piggyback-name-tag",
        metavar="KEY",
        help="Name the piggyback host of each EC2 instance after the value of the AWS tag with "
        "this key. The key must match exactly, because AWS tag keys are case-sensitive. Each "
        "character that a host name cannot contain (all except a-z, A-Z, 0-9, '-', '_' and '.') "
        "becomes '_'. An instance gets no host if it does not have the tag, or if the value is "
        "empty, longer than 240 characters or starts with '-' or '.'.",
    )
    parser.add_argument(
        "--ec2-piggyback-name-tag-add-instance-id",
        action="store_true",
        help="Add '_' and the instance ID to each host name from --ec2-piggyback-name-tag, for "
        "example 'web01_i-0abc12345def67890'. Then instances with the same tag value get "
        "different host names. With the instance ID, the tag value can have at most 220 "
        "characters.",
    )
    parser.add_argument(
        "--non-ec2-piggyback-template",
        type=NonEC2PiggybackTemplate,
        default=NonEC2PiggybackTemplate.LONG,
        help="The piggyback host name template to use for AWS objects other than EC2 instances. "
        "Can be 'long', 'short', 'name'. See the field help text in the special agent rule set for "
        "details about the options. Defaults to 'long'. Setting to 'name' uses the raw name of the "
        "object without applying a template. Changes in the piggyback name will cause the "
        "piggyback host to be reset.",
    )

    group_import_tags = parser.add_mutually_exclusive_group()
    group_import_tags.add_argument(
        "--ignore-all-tags",
        action="store_const",
        const=TagsImportPatternOption.ignore_all,
        dest="tag_key_pattern",
        help="By default, all AWS tags are written to the agent output, validated to meet the "
        "Checkmk label requirements and added as host labels to their respective piggyback host "
        "and/or as service labels to the respective service using the syntax "
        "'cmk/aws/tag/{key}:{value}'. With this option you can disable the import of AWS "
        "tags.",
    )
    group_import_tags.add_argument(
        "--import-matching-tags-as-labels",
        dest="tag_key_pattern",
        help="You can restrict the imported tags by specifying a pattern which the agent searches "
        "for in the key of the tag.",
    )
    group_import_tags.set_defaults(tag_key_pattern=TagsImportPatternOption.import_all)

    for service in AWS_SERVICES:
        if service.filter_by_names:
            parser.add_argument(
                f"--{service.key}-name",
                dest=f"{service.key}_names",
                action="append",
                help=f"Names for {service.title}",
            )
        if service.filter_by_tags:
            parser.add_argument(
                f"--{service.key}-tag-key",
                dest=f"{service.key}_tag_keys",
                action="append",
                help="Tag key for %s" % service.title,
            )
            parser.add_argument(
                f"--{service.key}-tag-value",
                dest=f"{service.key}_tag_values",
                action="append",
                help="Tag values for %s" % service.title,
            )
        if service.limits:
            parser.add_argument(
                "--%s-limits" % service.key,
                action="store_true",
                help="Monitor limits for %s" % service.title,
            )

    parser.add_argument(
        "--parallel-jobs",
        type=_positive_int,
        default=PARALLEL_JOBS,
        help="Query this many account regions at the same time. With 1, the agent queries"
        " them one after the other.",
    )
    parser.add_argument(
        "--connection-test",
        action="store_true",
        help="Run a connection test. No further agent code is executed.",
    )

    args = parser.parse_args(argv)
    if args.access_key_identity and args.secret is None and args.secret_id is None:
        parser.error("--access-key-identity requires --secret or --secret-id")
    if not (
        args.access_key_identity or args.profile or args.auth_native or args.auth_default_chain
    ):
        parser.error(
            "No authentication method given: Must provide --access-key-identity, --profile, "
            "--auth-native or --auth-default-chain"
        )
    spokes = args.accounts or args.organization
    if spokes and not args.spoke_role_name:
        parser.error("--account and --organization require --spoke-role-name")
    if args.spoke_external_id and not args.spoke_role_name:
        parser.error("--spoke-external-id requires --spoke-role-name")
    if (
        args.excluded_accounts or args.account_list_role_arn or args.include_management_account
    ) and not args.organization:
        parser.error(
            "--exclude-account, --account-list-role-arn and --include-management-account"
            " require --organization"
        )
    if args.account_list_external_id and not args.account_list_role_arn:
        parser.error("--account-list-external-id requires --account-list-role-arn")
    if args.ec2_piggyback_name_tag_add_instance_id and args.ec2_piggyback_name_tag is None:
        parser.error("--ec2-piggyback-name-tag-add-instance-id requires --ec2-piggyback-name-tag")
    if args.proxy not in ("FROM_ENVIRONMENT", "NO_PROXY"):
        try:
            parse_url(args.proxy)
        except LocationParseError:
            parser.error("--proxy URL did not parse")
    return args


def _positive_int(value: str) -> int:
    if (number := int(value)) < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _setup_logging(verbosity: int) -> None:
    # Disabling the root logger would not silence its children, such as botocore.
    silent = logging.CRITICAL + 1
    configure_logging(
        {0: silent, 1: logging.WARNING, 2: logging.INFO}.get(verbosity, logging.DEBUG)
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(_name_the_job)


def _name_the_job(record: logging.LogRecord) -> bool:
    # The jobs of several accounts and regions log at the same time. Their thread names
    # tell them apart.
    if record.threadName and record.threadName != "MainThread":
        record.name = f"{record.name} {record.threadName}"
    return True


def _sanitize_aws_services_params(
    g_aws_services: Sequence[str],
    r_aws_services: Sequence[str],
    r_and_g_aws_services: tuple[str] | tuple[()] = (),
) -> tuple[Sequence[str], Sequence[str]]:
    """
    Sort service keys into global and regional services by checking
    the service configuration of AWSServices.
    This abstracts the AWS structure from the GUI configuration.
    :param g_aws_services: all services in --global-services
    :param r_aws_services: all services in --services
    :param r_and_g_aws_services: services in --services which should also be run globally, e.g.
                                 WAFV2, which has regional and global firewalls; the regional ones
                                 can only be accessed from the corresponding region, the global
                                 ones only from us-east-1
    :return: two lists of global and regional services
    """
    aws_service_keys: set[str] = set()
    if g_aws_services is not None:
        aws_service_keys = aws_service_keys.union(g_aws_services)

    if r_aws_services is not None:
        aws_service_keys = aws_service_keys.union(r_aws_services)

    aws_services_map = {e.key: e for e in AWS_SERVICES}
    global_services = []
    regional_services = []
    for service_key in aws_service_keys:
        service_attrs = aws_services_map.get(service_key)
        if service_attrs is None:
            continue
        if service_attrs.global_service:
            global_services.append(service_key)
        else:
            regional_services.append(service_key)
            if service_key in r_and_g_aws_services:
                global_services.append(service_key)
    return global_services, regional_services


def _client_config(args: argparse.Namespace) -> botocore.config.Config:
    # The parallel jobs can hit the API rate limits of an account. Unlike the default
    # "legacy" mode, "standard" retries every throttling error AWS knows, waits a random
    # part of a growing time, and stops retrying when too many calls fail.
    return botocore.config.Config(retries={"mode": "standard"}, proxies=_proxies(args))


def _proxies(args: argparse.Namespace) -> dict[str, str] | None:
    match args.proxy:
        case "FROM_ENVIRONMENT":
            return None
        case "NO_PROXY":
            return {}
        case url:
            return {"https": url}


def _pass_proxy_to_credential_process(args: argparse.Namespace) -> None:
    # botocore starts the credential_process with the environment of the agent and offers
    # no other way to pass anything to it.
    if args.proxy_credential_process:
        match args.proxy:
            case "FROM_ENVIRONMENT":
                return
            case "NO_PROXY":
                # Best effort: Don't let the credential_process use the proxy from env
                os.environ["NO_PROXY"] = "*"
                os.environ["no_proxy"] = "*"
            case url:
                os.environ["HTTPS_PROXY"] = url


def configure_aws(args: argparse.Namespace) -> AWSConfig:
    aws_config = AWSConfig(
        args.hostname,
        args,
        (args.overall_tag_keys, args.overall_tag_values),
        (
            args.piggyback_naming_convention
            if args.ec2_piggyback_name_tag is None
            else TagNaming(args.ec2_piggyback_name_tag, args.ec2_piggyback_name_tag_add_instance_id)
        ),
        args.non_ec2_piggyback_template,
        args.tag_key_pattern,
        cloudfront_host_assignment=args.cloudfront_host_assignment,
    )
    for service_key, service_names, service_tags, service_limits in [
        ("ec2", args.ec2_names, (args.ec2_tag_keys, args.ec2_tag_values), args.ec2_limits),
        ("ebs", args.ebs_names, (args.ebs_tag_keys, args.ebs_tag_values), args.ebs_limits),
        ("s3", args.s3_names, (args.s3_tag_keys, args.s3_tag_values), args.s3_limits),
        (
            "glacier",
            args.glacier_names,
            (args.glacier_tag_keys, args.glacier_tag_values),
            args.glacier_limits,
        ),
        ("elb", args.elb_names, (args.elb_tag_keys, args.elb_tag_values), args.elb_limits),
        (
            "elbv2",
            args.elbv2_names,
            (args.elbv2_tag_keys, args.elbv2_tag_values),
            args.elbv2_limits,
        ),
        ("rds", args.rds_names, (args.rds_tag_keys, args.rds_tag_values), args.rds_limits),
        (
            "dynamodb",
            args.dynamodb_names,
            (args.dynamodb_tag_keys, args.dynamodb_tag_values),
            args.dynamodb_limits,
        ),
        (
            "wafv2",
            args.wafv2_names,
            (args.wafv2_tag_keys, args.wafv2_tag_values),
            args.wafv2_limits,
        ),
        (
            "lambda",
            args.lambda_names,
            (args.lambda_tag_keys, args.lambda_tag_values),
            args.lambda_limits,
        ),
        ("route53", args.route53_names, (args.route53_tag_keys, args.route53_tag_values), None),
        ("sns", args.sns_names, (args.sns_tag_keys, args.sns_tag_values), args.sns_limits),
        (
            "cloudfront",
            args.cloudfront_names,
            (args.cloudfront_tag_keys, args.cloudfront_tag_values),
            None,
        ),
        ("ecs", args.ecs_names, (args.ecs_tag_keys, args.ecs_tag_values), args.ecs_limits),
        (
            "elasticache",
            args.elasticache_names,
            (args.elasticache_tag_keys, args.elasticache_tag_values),
            args.elasticache_limits,
        ),
    ]:
        aws_config.add_single_service_config("%s_names" % service_key, service_names)
        aws_config.add_service_tags("%s_tags" % service_key, service_tags)
        aws_config.add_single_service_config("%s_limits" % service_key, service_limits)

    for arg in [
        "s3_requests",
        "cloudwatch_alarms_limits",
        "cloudwatch_alarms",
        "wafv2_cloudfront",
    ]:
        aws_config.add_single_service_config(arg, getattr(args, arg))

    return aws_config


def _hub_credentials_from_args(args: argparse.Namespace) -> HubCredentials:
    login: AccessKey | NativeIdentity | NamedProfile | DefaultCredentials
    if args.access_key_identity:
        login = AccessKey(
            args.access_key_identity,
            resolve_secret_option(args, ACCESS_KEY_SECRET_OPTION).reveal(),
        )
    elif args.profile:
        login = NamedProfile(args.profile)
    elif args.auth_native:
        login = NativeIdentity(args.auth_native)
    elif args.auth_default_chain:
        login = DefaultCredentials()
    else:
        # Flags are checked at arg parse, so this shouldn't happen
        raise ValueError("No authentication flag given")
    return HubCredentials(login, role_session_name(os.environ.get("OMD_SITE")))


def _spoke_accounts_from_args(args: argparse.Namespace) -> SpokeAccounts | None:
    if args.organization:
        accounts: Sequence[str] | Organization | OwnAccount = Organization(
            args.excluded_accounts or (),
            args.account_list_role_arn,
            args.account_list_external_id or None,
            args.include_management_account,
        )
    elif args.accounts:
        accounts = args.accounts
    elif args.spoke_role_name:
        accounts = OwnAccount()
    else:
        return None
    return SpokeAccounts(accounts, args.spoke_role_name, args.spoke_external_id or None)


def _test_connection(credentials: AwsCredentials) -> int:
    try:
        account_ids = credentials.monitored_account_ids()
        if credentials.account_listing_error is not None:
            raise credentials.account_listing_error
        for account_id in account_ids:
            credentials.open_account(account_id)
    except AwsAccessError as ae:
        sys.stderr.write(f"Connection failed with: {ae}\n")
        return 2
    return 0


def regions_not_enabled(
    session: boto3.session.Session, region: str, config: botocore.config.Config | None
) -> frozenset[str]:
    """The opt-in regions that the account of the session has not enabled.

    Empty if AWS does not tell, for example when the role may not call DescribeRegions.
    Then every configured region is queried, as before.
    """
    try:
        with CLIENT_LOCK:
            ec2 = session.client("ec2", region_name=region, config=config)
        regions = ec2.describe_regions(AllRegions=True).get("Regions", [])
    except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError) as e:
        LOGGER.warning("Cannot tell which regions are enabled: %(error)s", {"error": e})
        return frozenset()
    return not_opted_in(regions)


def not_opted_in(regions: Sequence[Mapping[str, str]]) -> frozenset[str]:
    """The regions of a DescribeRegions answer that need an opt-in the account has not given."""
    return frozenset(
        region["RegionName"] for region in regions if region.get("OptInStatus") == "not-opted-in"
    )


class RegionRun(NamedTuple):
    output: str
    has_exceptions: bool
    notes: Sequence[AgentInfoRow]
    access_error: AwsAccessError | None = None


class _AccountJobs(NamedTuple):
    # Not the AwsAccount: its session would stay alive until all accounts are written.
    account_id: str
    notes: Sequence[AgentInfoRow]
    runs: Sequence[Future[RegionRun]]


class _RegionJob(NamedTuple):
    services: Sequence[str]
    region: str
    sections_class: type[AWSSectionsGeneric | AWSSectionsUSEast]


class _RunSettings(NamedTuple):
    """What all accounts of one agent run share."""

    args: argparse.Namespace
    client_config: botocore.config.Config | None
    aws_config: AWSConfig
    global_services: Sequence[str]
    regional_services: Sequence[str]
    use_cache: bool


def _open_account(
    credentials: AwsCredentials,
    account_id: str,
    args: argparse.Namespace,
    regional_services: Sequence[str],
    client_config: botocore.config.Config | None,
) -> tuple[AwsAccount, Sequence[str], Sequence[AgentInfoRow]]:
    """The account, the regions to query in it, and the regions it has not enabled."""
    account = credentials.open_account(account_id)
    if not regional_services or not args.regions:
        return account, args.regions, []

    not_enabled = regions_not_enabled(account.session, args.global_service_region, client_config)
    enabled: list[str] = []
    notes: list[AgentInfoRow] = []
    for region in args.regions:
        if region in not_enabled:
            notes.append(
                AgentInfoRow("info", account.id, "Region is not enabled in this account", region)
            )
        else:
            enabled.append(region)
    return account, enabled, notes


def _run_region(
    args: argparse.Namespace,
    account: AwsAccount,
    account_config: AWSConfig,
    services: Sequence[str],
    region: str,
    sections_class: type[AWSSectionsGeneric | AWSSectionsUSEast],
    s3_limits_distributor: ResultDistributorS3Limits,
    use_cache: bool,
    client_config: botocore.config.Config | None,
) -> RegionRun:
    """Run the sections of one account in one region."""
    threading.current_thread().name = f"{account.id} {region}"
    output = io.StringIO()
    try:
        # The account's session for every region. init_sections below tells the sections
        # which region their clients belong to.
        sections = sections_class(
            args.hostname,
            account.session,
            account.id,
            debug=args.debug,
            config=client_config,
            output=output,
            account_name=account.name,
        )
        sections.init_sections(services, region, account_config, s3_limits_distributor)
        sections.run(use_cache=use_cache)
    except AwsAccessError as ae:
        LOGGER.warning("No access: %(error)s", {"error": ae})
        # Not raised: a raising job stops the whole run, and this only loses the account.
        # A new error: the traceback and the chained botocore error of the original one
        # hold frames that hold the account's session.
        return RegionRun(output.getvalue(), False, (), AwsAccessError(str(ae)))
    except AssertionError:
        if args.debug:
            raise
        return RegionRun(output.getvalue(), False, ())
    except Exception:
        if args.debug:
            raise
        LOGGER.exception("Region run failed")
        return RegionRun(output.getvalue(), True, ())
    notes = [
        *(
            AgentInfoRow("info", account.id, f"A service control policy denies {name}", region)
            for name in sections.denied_by_scp
        ),
        *(
            AgentInfoRow("problem", account.id, problem.summary, region, problem.details)
            for problem in sections.problems
        ),
    ]
    return RegionRun(output.getvalue(), False, notes)


def agent_aws_main(args: argparse.Namespace) -> int:
    _setup_logging(args.verbose)

    client_config = _client_config(args)
    _pass_proxy_to_credential_process(args)
    # One credential owner for the whole run. The connection test and the agent run take
    # the same one, so both resolve credentials through the same path.
    credentials = AwsCredentials(
        _hub_credentials_from_args(args),
        args.global_service_region,
        client_config,
        _spoke_accounts_from_args(args),
        AccountListStore(args.hostname),
    )

    if args.connection_test:
        return _test_connection(credentials)

    if not (account_ids := _monitored_account_ids(credentials)):
        return 0

    settings = _prepare_run(args, client_config)
    with JobPool(args.parallel_jobs) as pool:
        accounts = [
            _start_account(pool, credentials, account_id, settings) for account_id in account_ids
        ]
    exit_code = _write_output(accounts, _listing_error_rows(credentials))
    LOGGER.debug("%(api_calls)s", {"api_calls": API_CALLS.summary()})
    return exit_code


def _monitored_account_ids(credentials: AwsCredentials) -> Sequence[str]:
    """The accounts to monitor. Empty if there are none, after the agent info told why."""
    try:
        account_ids = credentials.monitored_account_ids()
    except AwsAccessError as ae:
        LOGGER.warning("Cannot list the accounts to monitor: %(error)s", {"error": ae})
        write_agent_info([AgentInfoRow("error", reason=str(ae))])
        return []
    if not account_ids:
        # Only an organization can leave nothing: every account is excluded or inactive.
        write_agent_info(
            [
                *_listing_error_rows(credentials),
                AgentInfoRow(
                    "error",
                    reason="No active account of the organization is left to monitor."
                    " Check the excluded account IDs.",
                ),
            ]
        )
    return account_ids


def _prepare_run(
    args: argparse.Namespace, client_config: botocore.config.Config | None
) -> _RunSettings:
    aws_config = configure_aws(args)

    global_services, regional_services = _sanitize_aws_services_params(
        args.global_services, args.services, r_and_g_aws_services=("wafv2",)
    )

    if regional_services and not args.regions:
        LOGGER.error(
            (
                "You have to specify a region for the services: %(services)s."
                " Otherwise data for these services cannot be fetched."
            ),
            {"services": ", ".join(regional_services)},
        )

    return _RunSettings(
        args=args,
        client_config=client_config,
        aws_config=aws_config,
        global_services=global_services,
        regional_services=regional_services,
        use_cache=aws_config.is_up_to_date() and not args.no_cache,
    )


def _start_account(
    pool: JobPool, credentials: AwsCredentials, account_id: str, settings: _RunSettings
) -> tuple[str, _AccountJobs | AwsAccessError]:
    """Open the account and submit one job per region. The jobs run in the background."""
    try:
        # Runs in the main thread, because the jobs below need its result. It still takes a
        # slot, since opening the account calls AWS like a job does.
        with pool.slot():
            account, regions, notes = _open_account(
                credentials,
                account_id,
                settings.args,
                settings.regional_services,
                settings.client_config,
            )
    except AwsAccessError as ae:
        return account_id, ae

    account_config = settings.aws_config.for_account(account.id)
    # Collects the S3 limits across the regions of this account, so it must not be
    # shared with other accounts.
    s3_limits_distributor = ResultDistributorS3Limits(regions[0] if regions else None)
    # Each submit waits for a free slot and then runs the job in a worker thread. The jobs
    # run in parallel, also with the jobs of the (other) accounts before and after this one.
    runs = [
        pool.submit(
            _run_region,
            settings.args,
            account,
            account_config,
            job.services,
            job.region,
            job.sections_class,
            s3_limits_distributor,
            settings.use_cache,
            settings.client_config,
        )
        for job in _region_jobs(settings, regions)
    ]
    return account_id, _AccountJobs(account.id, notes, runs)


def _region_jobs(settings: _RunSettings, regions: Sequence[str]) -> list[_RegionJob]:
    """One job for the global services, and one per region for the regional services."""
    jobs: list[_RegionJob] = []
    if settings.global_services:
        jobs.append(
            _RegionJob(
                settings.global_services, settings.args.global_service_region, AWSSectionsUSEast
            )
        )
    if settings.regional_services:
        jobs += [
            _RegionJob(settings.regional_services, region, AWSSectionsGeneric) for region in regions
        ]
    return jobs


def _listing_error_rows(credentials: AwsCredentials) -> list[AgentInfoRow]:
    if (error := credentials.account_listing_error) is None:
        return []
    return [
        AgentInfoRow(
            "error", reason=f"{error}. Monitoring the accounts of the last successful listing"
        )
    ]


def _write_output(
    accounts: Sequence[tuple[str, _AccountJobs | AwsAccessError]],
    run_rows: Sequence[AgentInfoRow],
) -> int:
    """Write the output of all accounts and the agent info. 1 if a section had exceptions."""
    # The output follows the order of the accounts and regions, whichever job finished first.
    has_exceptions = False
    agent_info = list(run_rows)
    for account_id, jobs in accounts:
        if isinstance(jobs, AwsAccessError):
            # Only this account is lost. The others still get monitored.
            agent_info.append(AgentInfoRow("error", account_id, str(jobs)))
            continue
        account_info, account_has_exceptions = _write_account_output(account_id, jobs)
        agent_info += account_info
        has_exceptions |= account_has_exceptions

    write_agent_info(agent_info)
    return 1 if has_exceptions else 0


def _write_account_output(
    account_id: str, jobs: _AccountJobs
) -> tuple[Sequence[AgentInfoRow], bool]:
    """Wait for the jobs of one account and write their output.

    Returns the agent info of the account, and whether a section had exceptions.
    """
    error: AwsAccessError | None = None
    has_exceptions = False
    notes = list(jobs.notes)
    for run in jobs.runs:
        region_run = run.result()
        if region_run.access_error is not None:
            error = error or region_run.access_error
            continue
        sys.stdout.write(region_run.output)
        has_exceptions |= region_run.has_exceptions
        notes += region_run.notes
    if error is not None:
        return [AgentInfoRow("error", account_id, str(error))], has_exceptions
    return [AgentInfoRow("ok", jobs.account_id), *notes], has_exceptions


@report_agent_crashes(AGENT, __version__)
def main() -> int:
    return agent_aws_main(parse_arguments(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
