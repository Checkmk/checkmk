#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import logging
from collections.abc import Mapping, Sequence

import pytest

from cmk.plugins.aws_v2.special_agent.config import (
    CloudFrontHostAssignment,
    HostNaming,
    NamingConvention,
    NonEC2PiggybackTemplate,
    TagNaming,
)
from cmk.plugins.aws_v2.special_agent.hosts import (
    AccountScope,
    ClassicLoadBalancer,
    CloudFrontDistribution,
    DynamoDBTable,
    EBSAttachment,
    ec2_instance_hosts,
    ECSCluster,
    ElastiCacheNode,
    GlacierVault,
    HostedResource,
    LambdaFunction,
    LoadBalancerV2,
    PiggybackResource,
    RDSInstance,
    S3Bucket,
    SNSTopic,
    target_host,
    TargetHost,
    WAFV2WebACL,
)

DEFAULT_NAMING = HostNaming(
    ec2=NamingConvention.ip_region_instance,
    non_ec2=NonEC2PiggybackTemplate.LONG,
    cloudfront=CloudFrontHostAssignment.account,
    account_id="333333333333",
)
DOMAIN_HOST_NAMING = HostNaming(
    ec2=NamingConvention.ip_region_instance,
    non_ec2=NonEC2PiggybackTemplate.LONG,
    cloudfront=CloudFrontHostAssignment.origin_domain,
    account_id="333333333333",
)

INSTANCE = {
    "InstanceId": "i-0abc",
    "PrivateIpAddress": "10.0.0.1",
    "PrivateDnsName": "ip-10-0-0-1.ec2.internal",
}


@pytest.mark.parametrize(
    ("convention", "expected"),
    [
        pytest.param(
            NamingConvention.ip_region_instance,
            "10.0.0.1-eu-central-1-i-0abc",
            id="ip region instance",
        ),
        pytest.param(
            NamingConvention.private_dns_name, "ip-10-0-0-1.ec2.internal", id="private dns name"
        ),
    ],
)
def test_ec2_instance_host_follows_the_naming_convention(
    convention: NamingConvention, expected: str
) -> None:
    naming = HostNaming(
        ec2=convention,
        non_ec2=NonEC2PiggybackTemplate.LONG,
        cloudfront=CloudFrontHostAssignment.account,
    )

    assert ec2_instance_hosts([INSTANCE], "eu-central-1", naming).hosts == [(expected, INSTANCE)]


@pytest.mark.parametrize(
    ("convention", "instance"),
    [
        pytest.param(
            NamingConvention.private_dns_name,
            {"InstanceId": "i-0abc", "PrivateIpAddress": "10.0.0.1"},
            id="no dns name",
        ),
        pytest.param(
            NamingConvention.private_dns_name,
            {"InstanceId": "i-0abc", "PrivateIpAddress": "10.0.0.1", "PrivateDnsName": ""},
            id="empty dns name",
        ),
        pytest.param(
            NamingConvention.ip_region_instance,
            {"InstanceId": "i-0abc", "PrivateDnsName": "ip-10-0-0-1.ec2.internal"},
            id="no ip address",
        ),
    ],
)
def test_ec2_instance_without_a_name_has_no_host(
    convention: NamingConvention, instance: Mapping[str, object]
) -> None:
    naming = HostNaming(
        ec2=convention,
        non_ec2=NonEC2PiggybackTemplate.LONG,
        cloudfront=CloudFrontHostAssignment.account,
    )

    assert not ec2_instance_hosts([instance], "eu-central-1", naming).hosts


NAME_TAG_NAMING = HostNaming(
    ec2=TagNaming("Name"),
    non_ec2=NonEC2PiggybackTemplate.LONG,
    cloudfront=CloudFrontHostAssignment.account,
)


def _instance_with_tags(**tags: str) -> Mapping[str, object]:
    return {**INSTANCE, "Tags": [{"Key": key, "Value": value} for key, value in tags.items()]}


@pytest.mark.parametrize(
    ("tag_value", "expected"),
    [
        pytest.param("web01", "web01", id="valid value -> unchanged"),
        pytest.param("web-01.prod_eu", "web-01.prod_eu", id="dash dot underscore -> unchanged"),
        pytest.param("web server/01", "web_server_01", id="space and slash -> underscore"),
        pytest.param("a:b=c+d@e", "a_b_c_d_e", id="colon equals plus at -> underscore"),
        pytest.param("Müller", "M_ller", id="non-ascii letter -> underscore"),
        pytest.param(" web", "_web", id="leading space -> leading underscore"),
        pytest.param("x" * 240, "x" * 240, id="240 chars -> unchanged"),
    ],
)
def test_ec2_instance_host_is_named_after_the_tag_value(tag_value: str, expected: str) -> None:
    instance = _instance_with_tags(Name=tag_value)

    hosts = ec2_instance_hosts([instance], "eu-central-1", NAME_TAG_NAMING).hosts

    assert hosts == [(expected, instance)]


@pytest.mark.parametrize(
    "instance",
    [
        pytest.param(INSTANCE, id="no tags -> no host"),
        pytest.param(_instance_with_tags(Owner="me"), id="other tag only -> no host"),
        pytest.param(_instance_with_tags(name="web01"), id="key in other case -> no host"),
        pytest.param(_instance_with_tags(Name=""), id="empty value -> no host"),
        pytest.param(_instance_with_tags(Name="x" * 241), id="241 chars -> no host"),
        pytest.param(_instance_with_tags(Name="-web"), id="leading dash -> no host"),
        pytest.param(_instance_with_tags(Name=".web"), id="leading dot -> no host"),
    ],
)
def test_ec2_instance_without_a_usable_tag_has_no_host(instance: Mapping[str, object]) -> None:
    assert not ec2_instance_hosts([instance], "eu-central-1", NAME_TAG_NAMING).hosts


def _named_instance(instance_id: str, name: str) -> Mapping[str, object]:
    return {"InstanceId": instance_id, "Tags": [{"Key": "Name", "Value": name}]}


@pytest.mark.parametrize(
    ("instances", "expected"),
    [
        pytest.param(
            [_named_instance("i-1", "web01"), _named_instance("i-2", "web01")],
            [],
            id="same tag value -> no host",
        ),
        pytest.param(
            [_named_instance("i-1", "web/01"), _named_instance("i-2", "web 01")],
            [],
            id="same name after conversion -> no host",
        ),
        pytest.param(
            [
                _named_instance("i-1", "web01"),
                _named_instance("i-2", "web01"),
                _named_instance("i-3", "db01"),
            ],
            [("db01", _named_instance("i-3", "db01"))],
            id="unique name next to a collision -> host",
        ),
        pytest.param(
            [_named_instance("i-1", "web01"), _named_instance("i-1", "web01")],
            [("web01", _named_instance("i-1", "web01"))],
            id="same instance listed twice -> one host",
        ),
    ],
)
def test_only_ec2_instances_with_a_unique_host_name_get_a_host(
    instances: Sequence[Mapping[str, object]], expected: Sequence[tuple[str, Mapping[str, object]]]
) -> None:
    assert ec2_instance_hosts(instances, "eu-central-1", NAME_TAG_NAMING).hosts == expected


INSTANCE_ID_NAMING = HostNaming(
    ec2=TagNaming("Name", add_instance_id=True),
    non_ec2=NonEC2PiggybackTemplate.LONG,
    cloudfront=CloudFrontHostAssignment.account,
)


@pytest.mark.parametrize(
    ("tag_value", "expected"),
    [
        pytest.param(
            "web01", "web01_i-0abc", id="valid value -> value, underscore and instance id"
        ),
        pytest.param("web 01", "web_01_i-0abc", id="space -> underscore before the instance id"),
        pytest.param("x" * 233, "x" * 233 + "_i-0abc", id="240 chars with the id -> host"),
    ],
)
def test_ec2_instance_host_ends_with_the_instance_id(tag_value: str, expected: str) -> None:
    instance = _instance_with_tags(Name=tag_value)

    hosts = ec2_instance_hosts([instance], "eu-central-1", INSTANCE_ID_NAMING).hosts

    assert hosts == [(expected, instance)]


@pytest.mark.parametrize(
    "tag_value",
    [
        pytest.param("x" * 234, id="241 chars with the id -> no host"),
        pytest.param("", id="empty value -> no host, not only the instance id"),
    ],
)
def test_ec2_instance_without_a_usable_tag_has_no_host_with_the_instance_id(
    tag_value: str,
) -> None:
    instance = _instance_with_tags(Name=tag_value)

    assert not ec2_instance_hosts([instance], "eu-central-1", INSTANCE_ID_NAMING).hosts


def test_ec2_instances_with_the_same_tag_value_get_a_host_with_the_instance_id() -> None:
    instances = [_named_instance("i-1", "web01"), _named_instance("i-2", "web01")]

    hosts = ec2_instance_hosts(instances, "eu-central-1", INSTANCE_ID_NAMING).hosts

    assert hosts == [("web01_i-1", instances[0]), ("web01_i-2", instances[1])]


def test_ec2_instances_with_the_same_host_name_are_reported_as_a_collision() -> None:
    instances = [
        _named_instance("i-1", "web01"),
        _named_instance("i-2", "web01"),
        _named_instance("i-3", "db01"),
    ]

    collisions = ec2_instance_hosts(instances, "eu-central-1", NAME_TAG_NAMING).collisions

    assert [(collision.summary, collision.details) for collision in collisions] == [
        (
            "2 EC2 instances get the same host name web01. None of them is monitored.",
            "Instance IDs: i-1, i-2",
        )
    ]


def test_ec2_instances_with_the_same_host_name_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    instances = [_named_instance("i-1", "web01"), _named_instance("i-2", "web01")]

    ec2_instance_hosts(instances, "eu-central-1", NAME_TAG_NAMING)

    assert caplog.messages == [
        (
            "EC2 instances i-1, i-2 in region eu-central-1 get the same host name web01. "
            "None of them is monitored."
        )
    ]


@pytest.mark.parametrize(
    ("resource", "expected"),
    [
        pytest.param(
            ClassicLoadBalancer(
                "elb", "arn:aws:elasticloadbalancing:eu-central-1:123456789012:loadbalancer/elb"
            ),
            "aws_elasticloadbalancing_loadbalancer_elb_3a50c4d7",
            id="classic load balancer",
        ),
        pytest.param(
            LoadBalancerV2(
                "alb",
                "arn:aws:elasticloadbalancing:eu-central-1:123456789012:loadbalancer/app/alb/50dc6c495c0c9188",
            ),
            "aws_elasticloadbalancing_loadbalancer_alb_48da024d",
            id="load balancer v2",
        ),
        pytest.param(
            DynamoDBTable("users", "arn:aws:dynamodb:eu-central-1:111122223333:table/users"),
            "aws_dynamodb_table_users_a93630d8",
            id="dynamodb table",
        ),
        pytest.param(
            WAFV2WebACL(
                "api-protection",
                "arn:aws:wafv2:eu-central-1:111122223333:regional/webacl/api-protection/a1b2c3d4-5678-90ab-cdef-111122223333",
            ),
            "aws_wafv2_webacl_api-protection_a8d53eb5",
            id="web acl",
        ),
        pytest.param(
            GlacierVault("my-vault", "arn:aws:glacier:eu-central-1:123456789012:vaults/my-vault"),
            "aws_glacier_vault_my-vault_a87a2b00",
            id="glacier vault",
        ),
        pytest.param(
            S3Bucket("bucket", "arn:aws:s3:::bucket"),
            "aws_s3_bucket_bucket_5c001db1",
            id="s3 bucket",
        ),
        pytest.param(
            SNSTopic("orders", "arn:aws:sns:eu-central-1:111122223333:orders"),
            "aws_sns_topic_orders_e19f6fbb",
            id="sns topic",
        ),
        pytest.param(
            LambdaFunction(
                "function", "arn:aws:lambda:eu-central-1:123456789012:function:function"
            ),
            "aws_lambda_function_function_6086769b",
            id="lambda function",
        ),
        pytest.param(
            ECSCluster("orders", "arn:aws:ecs:eu-central-1:111122223333:cluster/orders"),
            "aws_ecs_cluster_orders_0037a65b",
            id="ecs cluster",
        ),
    ],
)
def test_resource_goes_to_a_host_of_its_own(resource: PiggybackResource, expected: str) -> None:
    assert target_host(resource, DEFAULT_NAMING) == expected


def test_sns_topics_with_the_same_name_in_two_regions_go_to_two_hosts() -> None:
    assert target_host(
        SNSTopic("topic", "arn:aws:sns:eu-central-1:111122223333:topic"), DEFAULT_NAMING
    ) != target_host(SNSTopic("topic", "arn:aws:sns:us-east-1:111122223333:topic"), DEFAULT_NAMING)


def test_ecs_clusters_with_the_same_name_in_two_regions_go_to_two_hosts() -> None:
    assert target_host(
        ECSCluster("cluster", "arn:aws:ecs:eu-central-1:111122223333:cluster/cluster"),
        DEFAULT_NAMING,
    ) != target_host(
        ECSCluster("cluster", "arn:aws:ecs:us-east-1:111122223333:cluster/cluster"),
        DEFAULT_NAMING,
    )


@pytest.mark.parametrize(
    "other_arn",
    [
        pytest.param(
            "arn:aws:lambda:us-east-1:123456789012:function:function", id="another region"
        ),
        pytest.param(
            "arn:aws:lambda:eu-central-1:210987654321:function:function", id="another account"
        ),
    ],
)
def test_lambda_functions_with_the_same_name_and_another_arn_go_to_two_hosts(
    other_arn: str,
) -> None:
    function = LambdaFunction(
        "function", "arn:aws:lambda:eu-central-1:123456789012:function:function"
    )

    assert target_host(function, DEFAULT_NAMING) != target_host(
        LambdaFunction("function", other_arn), DEFAULT_NAMING
    )


def test_regional_and_global_web_acls_with_the_same_name_go_to_two_hosts() -> None:
    regional = WAFV2WebACL(
        "acl", "arn:aws:wafv2:us-east-1:123456789012:regional/webacl/acl/a1b2c3d4"
    )
    global_ = WAFV2WebACL("acl", "arn:aws:wafv2:us-east-1:123456789012:global/webacl/acl/e5f6a7b8")

    assert target_host(regional, DEFAULT_NAMING) != target_host(global_, DEFAULT_NAMING)


def test_lambda_function_host_follows_the_short_template() -> None:
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=NonEC2PiggybackTemplate.SHORT,
        cloudfront=CloudFrontHostAssignment.account,
    )
    function = LambdaFunction(
        "function", "arn:aws:lambda:eu-central-1:123456789012:function:function"
    )

    assert target_host(function, naming) == "function_6086769b"


def test_lambda_function_host_follows_the_name_template() -> None:
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=NonEC2PiggybackTemplate.NAME,
        cloudfront=CloudFrontHostAssignment.account,
    )
    function = LambdaFunction(
        "function", "arn:aws:lambda:eu-central-1:123456789012:function:function"
    )

    assert target_host(function, naming) == "function"


@pytest.mark.parametrize("name", [".function", "-function", "-.function"])
@pytest.mark.parametrize(
    ("template", "expected"),
    [
        pytest.param(NonEC2PiggybackTemplate.SHORT, "function_6086769b", id="short"),
        pytest.param(NonEC2PiggybackTemplate.NAME, "function", id="name"),
    ],
)
def test_template_drops_the_characters_a_host_name_cannot_start_with(
    name: str, template: NonEC2PiggybackTemplate, expected: str
) -> None:
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=template,
        cloudfront=CloudFrontHostAssignment.account,
    )
    function = LambdaFunction(name, "arn:aws:lambda:eu-central-1:123456789012:function:function")

    assert target_host(function, naming) == expected


@pytest.mark.parametrize("name", ["---", "-.-", "..."])
def test_unusable_name_falls_back_to_short_template(name: str) -> None:
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=NonEC2PiggybackTemplate.NAME,
        cloudfront=CloudFrontHostAssignment.account,
    )
    function = LambdaFunction(name, "arn:aws:lambda:eu-central-1:123456789012:function:function")

    assert target_host(function, naming) == "_6086769b"


def test_ebs_attachment_goes_to_the_host_of_its_monitored_instance() -> None:
    attachment = EBSAttachment(TargetHost("instance-host"))

    assert target_host(attachment, DEFAULT_NAMING) == "instance-host"


def test_cloudfront_distribution_goes_to_its_origin_domain_host_when_assigned() -> None:
    distribution = CloudFrontDistribution(
        "E2RAYOVSSL6ZM3",
        "origin.example.com",
        "arn:aws:cloudfront::111122223333:distribution/E2RAYOVSSL6ZM3",
    )

    assert target_host(distribution, DOMAIN_HOST_NAMING) == "origin.example.com"


def test_cloudfront_distribution_goes_to_its_own_host_when_assigned() -> None:
    distribution = CloudFrontDistribution(
        "E2RAYOVSSL6ZM3",
        "origin.example.com",
        "arn:aws:cloudfront::111122223333:distribution/E2RAYOVSSL6ZM3",
    )
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=NonEC2PiggybackTemplate.LONG,
        cloudfront=CloudFrontHostAssignment.distribution,
    )

    assert (
        target_host(distribution, naming) == "aws_cloudfront_distribution_E2RAYOVSSL6ZM3_348005b8"
    )


@pytest.mark.parametrize(
    "origin_domain", [pytest.param(None, id="none"), pytest.param("", id="empty")]
)
def test_cloudfront_distribution_without_origin_goes_to_the_account_host(
    origin_domain: str | None,
) -> None:
    distribution = CloudFrontDistribution(
        "E2RAYOVSSL6ZM3",
        origin_domain,
        "arn:aws:cloudfront::111122223333:distribution/E2RAYOVSSL6ZM3",
    )

    assert target_host(distribution, DOMAIN_HOST_NAMING) == "aws_account_333333333333"


@pytest.mark.parametrize(
    ("resource", "cloudfront"),
    [
        pytest.param(AccountScope(), CloudFrontHostAssignment.account, id="account"),
        pytest.param(
            EBSAttachment(None),
            CloudFrontHostAssignment.account,
            id="ebs attached to unmonitored instance",
        ),
        pytest.param(
            CloudFrontDistribution(
                "E2RAYOVSSL6ZM3",
                "origin.example.com",
                "arn:aws:cloudfront::111122223333:distribution/E2RAYOVSSL6ZM3",
            ),
            CloudFrontHostAssignment.account,
            id="cloudfront assigned to aws host",
        ),
        pytest.param(
            CloudFrontDistribution(
                "E2RAYOVSSL6ZM3",
                None,
                "arn:aws:cloudfront::111122223333:distribution/E2RAYOVSSL6ZM3",
            ),
            CloudFrontHostAssignment.origin_domain,
            id="cloudfront without origin",
        ),
    ],
)
def test_account_data_goes_to_the_account_host(
    resource: HostedResource, cloudfront: CloudFrontHostAssignment
) -> None:
    naming = HostNaming(
        ec2=NamingConvention.ip_region_instance,
        non_ec2=NonEC2PiggybackTemplate.LONG,
        cloudfront=cloudfront,
        account_id="333333333333",
    )

    assert target_host(resource, naming) == "aws_account_333333333333"


def test_elasticache_node_goes_to_a_host_per_node() -> None:
    node = ElastiCacheNode(
        "test-redis-cluster-3-0001-001",
        "arn:aws:elasticache:eu-central-1:111122223333:cluster:test-redis-cluster-3-0001-001",
    )

    assert (
        target_host(node, DEFAULT_NAMING)
        == "aws_elasticache_cluster_test-redis-cluster-3-0001-001_5546f68f"
    )


def test_elasticache_nodes_with_the_same_id_in_two_regions_go_to_two_hosts() -> None:
    assert target_host(
        ElastiCacheNode("node", "arn:aws:elasticache:eu-central-1:111122223333:cluster:node"),
        DEFAULT_NAMING,
    ) != target_host(
        ElastiCacheNode("node", "arn:aws:elasticache:us-east-1:111122223333:cluster:node"),
        DEFAULT_NAMING,
    )


def test_rds_instance_goes_to_a_host_per_instance() -> None:
    instance = RDSInstance("orders-db", "arn:aws:rds:eu-central-1:111122223333:db:orders-db")

    assert target_host(instance, DEFAULT_NAMING) == "aws_rds_db_orders-db_01cebf49"


def test_rds_instances_with_the_same_id_in_two_regions_go_to_two_hosts() -> None:
    assert target_host(
        RDSInstance("mydb", "arn:aws:rds:eu-central-1:111122223333:db:mydb"), DEFAULT_NAMING
    ) != target_host(
        RDSInstance("mydb", "arn:aws:rds:us-east-1:111122223333:db:mydb"), DEFAULT_NAMING
    )
