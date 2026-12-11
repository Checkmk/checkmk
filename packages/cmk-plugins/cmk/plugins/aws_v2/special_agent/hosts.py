#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The one place that decides which host the data of an AWS resource goes to.

Every section asks target_host for the host of its results, or ec2_instance_hosts for
the hosts of EC2 instances. Data about the AWS account or a region as a whole goes to the
piggyback host of the account, named aws_account_ followed by the account ID.
Some resources get a piggyback host of their own. Each resource type has its own host
name function below.
"""

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never, NewType, Self

from pydantic import BaseModel, Field

from .config import (
    CloudFrontHostAssignment,
    HostNaming,
    LOGGER,
    NamingConvention,
    NonEC2PiggybackTemplate,
    TagNaming,
)

TargetHost = NewType("TargetHost", str)
"""The name of a piggyback host."""


INVALID_HOST_NAME_CHAR = re.compile(r"[^-0-9a-zA-Z_.]")
PIGGYBACK_HASH_LENGTH = 8
_MAX_HOST_NAME_LENGTH = 240


@dataclass(frozen=True)
class AccountScope:
    """Data about the AWS account or one of its regions as a whole."""


class _Tag(BaseModel):
    key: str = Field(..., alias="Key")
    value: str = Field(..., alias="Value")


class _Instance(BaseModel):
    private_ip_address: str | None = Field(None, alias="PrivateIpAddress")
    private_dns_name: str | None = Field(None, alias="PrivateDnsName")
    instance_id: str = Field(..., alias="InstanceId")
    tags: list[_Tag] = Field(default_factory=list, alias="Tags")


@dataclass(frozen=True)
class EC2Instance:
    instance_id: str
    private_ip_address: str | None
    private_dns_name: str | None
    region: str
    tags: Mapping[str, str]

    @classmethod
    def from_api(cls, instance: Mapping[str, object], region: str) -> Self:
        parsed = _Instance.model_validate(instance)
        return cls(
            instance_id=parsed.instance_id,
            private_ip_address=parsed.private_ip_address,
            private_dns_name=parsed.private_dns_name,
            region=region,
            tags={tag.key: tag.value for tag in parsed.tags},
        )


@dataclass(frozen=True)
class EBSAttachment:
    """An EBS volume attached to an EC2 instance.

    instance_host is the host of that instance, or None if the agent does not monitor
    the instance.
    """

    instance_host: TargetHost | None


@dataclass(frozen=True)
class ClassicLoadBalancer:
    name: str
    arn: str  # Constructed from the name by us, the API doesn't include it.


@dataclass(frozen=True)
class LoadBalancerV2:
    name: str
    arn: str


@dataclass(frozen=True)
class DynamoDBTable:
    name: str
    arn: str


@dataclass(frozen=True)
class WAFV2WebACL:
    name: str
    arn: str


@dataclass(frozen=True)
class CloudFrontDistribution:
    distribution_id: str
    origin_domain: str | None
    """The domain name of the first origin, if the distribution has one."""
    arn: str


@dataclass(frozen=True)
class GlacierVault:
    name: str
    arn: str


@dataclass(frozen=True)
class S3Bucket:
    name: str
    arn: str


@dataclass(frozen=True)
class ElastiCacheNode:
    """An ElastiCache node, a cache cluster in the AWS API."""

    node_id: str
    arn: str


@dataclass(frozen=True)
class RDSInstance:
    instance_id: str
    arn: str


@dataclass(frozen=True)
class SNSTopic:
    name: str
    arn: str


@dataclass(frozen=True)
class LambdaFunction:
    name: str
    arn: str


@dataclass(frozen=True)
class ECSCluster:
    name: str
    arn: str


# Each of these resources always goes to a piggyback host of its own.
PiggybackResource = (
    ClassicLoadBalancer
    | LoadBalancerV2
    | DynamoDBTable
    | WAFV2WebACL
    | GlacierVault
    | S3Bucket
    | ElastiCacheNode
    | RDSInstance
    | SNSTopic
    | LambdaFunction
    | ECSCluster
)

HostedResource = AccountScope | EBSAttachment | CloudFrontDistribution | PiggybackResource


def target_host(resource: HostedResource, naming: HostNaming) -> TargetHost:
    """Decide the host that the data of an AWS resource goes to."""
    match resource:
        case AccountScope():
            return account_host(naming.account_id)
        case EBSAttachment():
            return _ebs_attachment_host(resource, naming.account_id)
        case ClassicLoadBalancer():
            return _classic_load_balancer_host(resource, naming.non_ec2)
        case LoadBalancerV2():
            return _load_balancer_v2_host(resource, naming.non_ec2)
        case DynamoDBTable():
            return _dynamodb_table_host(resource, naming.non_ec2)
        case WAFV2WebACL():
            return _wafv2_web_acl_host(resource, naming.non_ec2)
        case CloudFrontDistribution():
            return _cloudfront_distribution_host(resource, naming)
        case GlacierVault():
            return _glacier_vault_host(resource, naming.non_ec2)
        case S3Bucket():
            return _s3_bucket_host(resource, naming.non_ec2)
        case ElastiCacheNode():
            return _elasticache_node_host(resource, naming.non_ec2)
        case RDSInstance():
            return _rds_instance_host(resource, naming.non_ec2)
        case SNSTopic():
            return _sns_topic_host(resource, naming.non_ec2)
        case LambdaFunction():
            return _lambda_function_host(resource, naming.non_ec2)
        case ECSCluster():
            return _ecs_cluster_host(resource, naming.non_ec2)
        case _:
            assert_never(resource)


@dataclass(frozen=True)
class EC2HostCollision:
    """EC2 instances of one region that get the same host name."""

    host: TargetHost
    instance_ids: Sequence[str]

    @property
    def summary(self) -> str:
        return (
            f"{len(self.instance_ids)} EC2 instances get the same host name {self.host}. "
            "None of them is monitored."
        )

    @property
    def details(self) -> str:
        return f"Instance IDs: {', '.join(self.instance_ids)}"


@dataclass(frozen=True)
class EC2Hosts[T: Mapping[str, object]]:
    hosts: Sequence[tuple[TargetHost, T]]
    """The monitored EC2 instances with their hosts."""
    collisions: Sequence[EC2HostCollision]
    """The host names that more than one instance gets. None of these instances is monitored."""


def ec2_instance_hosts[T: Mapping[str, object]](
    instances: Iterable[T], region: str, naming: HostNaming
) -> EC2Hosts[T]:
    """Pair the EC2 instances of the API with their hosts.

    The agent does not monitor an instance without a host name, so it is left out.
    Different instances that get the same host name are left out, too. The input can hold
    the same instance more than once, and the agent monitors it once. The instances are
    those of one region of one account: instances in other regions or accounts can still get
    the same host name.
    """
    instances_by_host: dict[TargetHost, dict[str, T]] = {}
    for instance in instances:
        ec2_instance = EC2Instance.from_api(instance, region)
        host = _ec2_instance_host(ec2_instance, naming.ec2)
        if host is not None:
            instances_by_host.setdefault(host, {})[ec2_instance.instance_id] = instance
    hosts: list[tuple[TargetHost, T]] = []
    collisions: list[EC2HostCollision] = []
    for host, instances_by_id in instances_by_host.items():
        if len(instances_by_id) > 1:
            LOGGER.warning(
                "EC2 instances %(instance_ids)s in region %(region)s get the same host name "
                "%(host)s. None of them is monitored.",
                {"instance_ids": ", ".join(instances_by_id), "region": region, "host": host},
            )
            collisions.append(EC2HostCollision(host, tuple(instances_by_id)))
            continue
        [instance] = instances_by_id.values()
        hosts.append((host, instance))
    return EC2Hosts(hosts, collisions)


def account_host(account_id: str | None) -> TargetHost:
    if account_id is None:
        raise ValueError("The host of account data needs a config scoped to an account")
    return TargetHost(f"aws_account_{account_id}")


def _ec2_instance_host(
    instance: EC2Instance, convention: NamingConvention | TagNaming
) -> TargetHost | None:
    # PrivateIpAddress and InstanceId is available although the instance is stopped
    # When we terminate an instance, the instance gets the state "terminated":
    # https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-instance-lifecycle.html
    # The instance remains in this state about 60 minutes, after 60 minutes the
    # instance is no longer visible in the console.
    # In this case we do not deliever any data for this piggybacked host such that
    # the services go stable and Check_MK service reports "CRIT - Got not information".
    match convention:
        case NamingConvention.private_dns_name:
            return TargetHost(instance.private_dns_name) if instance.private_dns_name else None
        case NamingConvention.ip_region_instance:
            if instance.private_ip_address and instance.instance_id:
                return TargetHost(
                    f"{instance.private_ip_address}-{instance.region}-{instance.instance_id}"
                )
            return None
        case TagNaming(key=key, add_instance_id=add_instance_id):
            value = instance.tags.get(key)
            if not value:
                return None
            suffix = f"_{instance.instance_id}" if add_instance_id else ""
            return _target_host_if_valid(value + suffix)
        case _:
            assert_never(convention)


def _target_host_if_valid(name: str) -> TargetHost | None:
    """Replace each character that a host name cannot contain with "_".

    A name that gives no valid host name returns None: an empty name, a name that is too
    long, or a name that starts with "-" or ".".
    """
    if len(name) > _MAX_HOST_NAME_LENGTH:
        return None
    host_name = _sanitize_name(name)
    if not host_name or host_name[0] in "-.":
        return None
    return TargetHost(host_name)


def _ebs_attachment_host(attachment: EBSAttachment, account_id: str | None) -> TargetHost:
    if attachment.instance_host is None:
        return account_host(account_id)
    return attachment.instance_host


def _classic_load_balancer_host(
    load_balancer: ClassicLoadBalancer, template: NonEC2PiggybackTemplate
) -> TargetHost:
    return _hostname_with_hashed_arn(
        "elasticloadbalancing_loadbalancer", load_balancer.name, load_balancer.arn, template
    )


def _load_balancer_v2_host(
    load_balancer: LoadBalancerV2, template: NonEC2PiggybackTemplate
) -> TargetHost:
    return _hostname_with_hashed_arn(
        "elasticloadbalancing_loadbalancer", load_balancer.name, load_balancer.arn, template
    )


def _dynamodb_table_host(table: DynamoDBTable, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("dynamodb_table", table.name, table.arn, template)


def _wafv2_web_acl_host(web_acl: WAFV2WebACL, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("wafv2_webacl", web_acl.name, web_acl.arn, template)


def _cloudfront_distribution_host(
    distribution: CloudFrontDistribution, naming: HostNaming
) -> TargetHost:
    match naming.cloudfront:
        case CloudFrontHostAssignment.account:
            return account_host(naming.account_id)
        case CloudFrontHostAssignment.origin_domain:
            if distribution.origin_domain:
                return TargetHost(distribution.origin_domain)
            return account_host(naming.account_id)
        case CloudFrontHostAssignment.distribution:
            return _hostname_with_hashed_arn(
                "cloudfront_distribution",
                distribution.distribution_id,
                distribution.arn,
                naming.non_ec2,
            )
        case _:
            assert_never(naming.cloudfront)


def _glacier_vault_host(vault: GlacierVault, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("glacier_vault", vault.name, vault.arn, template)


def _s3_bucket_host(bucket: S3Bucket, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("s3_bucket", bucket.name, bucket.arn, template)


def _elasticache_node_host(node: ElastiCacheNode, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("elasticache_cluster", node.node_id, node.arn, template)


def _rds_instance_host(instance: RDSInstance, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("rds_db", instance.instance_id, instance.arn, template)


def _sns_topic_host(topic: SNSTopic, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("sns_topic", topic.name, topic.arn, template)


def _lambda_function_host(
    function: LambdaFunction, template: NonEC2PiggybackTemplate
) -> TargetHost:
    return _hostname_with_hashed_arn("lambda_function", function.name, function.arn, template)


def _ecs_cluster_host(cluster: ECSCluster, template: NonEC2PiggybackTemplate) -> TargetHost:
    return _hostname_with_hashed_arn("ecs_cluster", cluster.name, cluster.arn, template)


def _sanitize_name(name: str) -> str:
    """
    Replace each character that a host name cannot contain with "_".
    """
    return INVALID_HOST_NAME_CHAR.sub("_", name)


def _hash_arn(arn: str) -> str:
    """
    Generate a mostly-unique hash (partial sha256) from an ARN.
    """
    sha = hashlib.sha256(arn.encode("utf-8"), usedforsecurity=False).hexdigest()
    return sha[-PIGGYBACK_HASH_LENGTH:]


def _hostname_with_hashed_arn(
    resource_type: str,
    name: str,
    arn: str,
    template: NonEC2PiggybackTemplate,
) -> TargetHost:
    """
    Given an AWS resource type, a name and an ARN from AWS, create a piggyback host name.

    Template:
    LONG: aws_<resource type>_<name>_<ARN hash>
    SHORT: <name>_<ARN hash>
    NAME: <name>, which is not unique: resources that share a name share the host
    """

    name = _sanitize_name(name)
    arn_hash = _hash_arn(arn)
    match template:
        case NonEC2PiggybackTemplate.LONG:
            return TargetHost(f"aws_{resource_type}_{name}_{arn_hash}")
        case NonEC2PiggybackTemplate.SHORT:
            # Checkmk ignores piggyback hosts whose name starts with "-" or ".".
            return TargetHost(f"{name.lstrip('-.')}_{arn_hash}")
        case NonEC2PiggybackTemplate.NAME:
            # Checkmk ignores piggyback hosts whose name starts with "-" or ".".
            stripped = name.lstrip("-.")
            if not stripped:
                # Nothing is left of the name, so it cannot be a host name on its own.
                return _hostname_with_hashed_arn(
                    resource_type, name, arn, NonEC2PiggybackTemplate.SHORT
                )
            return TargetHost(stripped)
