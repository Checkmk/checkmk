#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import argparse
import copy
import hashlib
import json
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Literal, Self, TypedDict

import botocore.exceptions

from cmk.server_side_programs.v1 import Storage

AGENT = "aws_v2"

LOGGER = logging.getLogger(f"agent_{AGENT}")


AWS_DOC_URL = "https://docs.checkmk.com/latest/en/monitoring_aws.html"


# botocore's error message may quote the command output, which may hold secrets.
BAD_CREDENTIAL_PROCESS_OUTPUT = (
    "The credential_process of the AWS config profile printed no valid credentials."
    f" Run its command as the site user to see what it prints. See {AWS_DOC_URL}"
)


class AwsAccessError(Exception):
    pass


def describe_credential_failure(error: Exception) -> str:
    """Turn a botocore error into a message the user can act on.

    Most of those messages already name the provider or the setting that failed, so they
    only need the documentation link. NoCredentialsError is the exception: it says no
    more than "Unable to locate credentials", so it gets the chain spelled out.
    """
    if isinstance(error, botocore.exceptions.NoCredentialsError):
        return (
            "No AWS credentials found. Tried, in this order: environment variables,"
            " a role assumed via the shared config file, a web identity token, AWS SSO,"
            " the shared credentials file, an external credential_process,"
            " the shared config file, the container credentials endpoint,"
            " and the EC2 instance metadata service."
            f" See {AWS_DOC_URL}"
        )
    if (
        isinstance(error, botocore.exceptions.CredentialRetrievalError)
        and error.kwargs.get("provider") == "custom-process"
    ):
        # botocore puts the output of the command into the message. That output may hold
        # anything, secrets included, so it is not repeated here.
        return (
            "The credential_process of the AWS config profile failed. Run its command as the"
            " user that runs the agent, on the Checkmk site or on the Relay, to see why."
            f" See {AWS_DOC_URL}"
        )
    if isinstance(error, botocore.exceptions.ProfileNotFound):
        return (
            f"The AWS profile {error.kwargs.get('profile')!r} is in neither"
            f" {_aws_file('AWS_CONFIG_FILE', '~/.aws/config')} nor"
            f" {_aws_file('AWS_SHARED_CREDENTIALS_FILE', '~/.aws/credentials')}."
            " The agent reads these files on the machine that runs it: the Checkmk site,"
            f" or the Relay if the host is monitored through one. See {AWS_DOC_URL}"
        )
    if isinstance(error, OSError):
        # botocore starts the credential_process itself and lets this through, for example
        # when the command does not exist or is not executable.
        return f"Cannot run the credential_process of the AWS config profile: {error}"
    if isinstance(error, botocore.exceptions.BotoCoreError):
        # A client-side failure: credentials, configuration or transport.
        return f"{error} See {AWS_DOC_URL}"
    # An error AWS itself returned. The docs on setting up access do not help here.
    return str(error)


def _aws_file(variable: str, default: str) -> str:
    return str(Path(os.environ.get(variable, default)).expanduser())


class RawTag(TypedDict):
    Name: str
    Values: Sequence[str]


OverallTags = tuple[Sequence[str] | None, Sequence[str] | None]

RawTags = list[RawTag]


Tags = list[Mapping[Literal["Key", "Value"], str]]


class NamingConvention(Enum):
    ip_region_instance = "ip_region_instance"
    private_dns_name = "private_dns_name"


@dataclass(frozen=True)
class TagNaming:
    key: str
    add_instance_id: bool = False


class CloudFrontHostAssignment(Enum):
    """Where the data of a CloudFront distribution goes. The values are those of the rule."""

    account = "aws_host"
    origin_domain = "domain_host"
    distribution = "distribution_host"


class NonEC2PiggybackTemplate(Enum):
    """For non-EC2 piggyback hosts, which template should be used?"""

    LONG = "long"
    SHORT = "short"
    NAME = "name"


@dataclass(frozen=True)
class HostNaming:
    """The rule settings that the host names of AWS resources depend on.

    See hosts.target_host. The CloudFront section also reads cloudfront for its name.
    """

    ec2: NamingConvention | TagNaming
    non_ec2: NonEC2PiggybackTemplate
    cloudfront: CloudFrontHostAssignment
    account_id: str | None = None


class TagsImportPatternOption(Enum):
    ignore_all = "IGNORE_ALL"
    import_all = "IMPORT_ALL"


TagsOption = str | Literal[TagsImportPatternOption.ignore_all, TagsImportPatternOption.import_all]


class AWSConfig:
    def __init__(
        self,
        hostname: str,
        sys_argv: argparse.Namespace,
        overall_tags: OverallTags,
        piggyback_naming_convention: NamingConvention | TagNaming,
        non_ec2_piggyback_template: NonEC2PiggybackTemplate,
        tags_option: TagsOption = TagsImportPatternOption.import_all,
        *,
        cloudfront_host_assignment: CloudFrontHostAssignment = CloudFrontHostAssignment.account,
    ) -> None:
        self.hostname = hostname
        self._overall_tags = self._prepare_tags(overall_tags)
        self.service_config: dict = {}
        self._config_hash_storage = Storage(AGENT, hostname)
        self._config_hash_key = "config_hash"
        self._current_config_hash = self._compute_config_hash(sys_argv)
        self.host_naming = HostNaming(
            ec2=piggyback_naming_convention,
            non_ec2=non_ec2_piggyback_template,
            cloudfront=cloudfront_host_assignment,
        )
        self.tags_option = tags_option
        self.account_id: str | None = None

    def for_account(self, account_id: str) -> Self:
        """The same rule settings, scoped to one AWS account. Sections need this scope.

        The data of the account goes to a piggyback host named aws_account_ followed by the
        account ID.
        """
        account_config = copy.deepcopy(self)
        account_config.account_id = account_id
        account_config.host_naming = replace(self.host_naming, account_id=account_id)
        return account_config

    def add_service_tags(self, tags_key: str, tags: OverallTags) -> None:
        """Convert commandline input
        from
            (['foo', 'foo', 'aaa', 'aaa', ...], ['bar', 'baz', 'bbb', 'ccc', ...])
        to
            Filters=[{'Name': 'tag:foo', 'Values': ['bar', 'baz']},
                     {'Name': 'tag:aaa', 'Values': ['bbb', 'ccc']}, ...]
        as we need in API methods if and only if keys AND values are set.
        """
        self.service_config.setdefault(tags_key, None)
        keys, values = tags
        if keys and values:
            self.service_config[tags_key] = self._prepare_tags(tags)
        elif self._overall_tags:
            self.service_config[tags_key] = self._overall_tags

    @staticmethod
    def _prepare_tags(
        tags: OverallTags,
    ) -> RawTags | None:
        keys, values = tags
        if keys is None or values is None:
            return None

        grouped: dict[str, list[str]] = {}
        for k, v in zip(keys, values):
            grouped.setdefault(k, []).append(v)
        return [{"Name": f"tag:{k}", "Values": v} for k, v in grouped.items()]

    def add_single_service_config(self, key: str, value: object | None) -> None:
        self.service_config.setdefault(key, value)

    @staticmethod
    def _compute_config_hash(sys_argv: argparse.Namespace) -> str:
        filtered_sys_argv = dict(
            filter(lambda el: el[0] not in ["debug", "verbose", "no_cache"], vars(sys_argv).items())
        )

        serialized = json.dumps(filtered_sys_argv, sort_keys=True, default=str)
        return hashlib.sha256(serialized.encode()).hexdigest()

    def is_up_to_date(self) -> bool:
        old_config_hash = self._load_config_hash()
        if old_config_hash is None:
            LOGGER.info(
                "AWSConfig: %(hostname)s: New config: '%(config_hash)s'",
                {"hostname": self.hostname, "config_hash": self._current_config_hash},
            )
            self._write_config_hash()
            return False

        if old_config_hash != self._current_config_hash:
            LOGGER.info(
                "AWSConfig: %(hostname)s: Config has changed: '%(old_config_hash)s' -> '%(config_hash)s'",
                {
                    "hostname": self.hostname,
                    "old_config_hash": old_config_hash,
                    "config_hash": self._current_config_hash,
                },
            )
            self._write_config_hash()
            return False

        LOGGER.debug(
            "AWSConfig: %(hostname)s: Config is up-to-date: '%(config_hash)s'",
            {"hostname": self.hostname, "config_hash": self._current_config_hash},
        )
        return True

    def _load_config_hash(self) -> str | None:
        return self._config_hash_storage.read(self._config_hash_key, default=None)

    def _write_config_hash(self) -> None:
        self._config_hash_storage.write(self._config_hash_key, self._current_config_hash)
