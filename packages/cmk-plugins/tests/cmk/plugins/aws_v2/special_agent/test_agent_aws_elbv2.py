#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import NamedTuple, Protocol, TypedDict

import pytest

from cmk.plugins.aws_v2.special_agent.config import (
    AWSConfig,
    NamingConvention,
    NonEC2PiggybackTemplate,
    OverallTags,
    TagsImportPatternOption,
    TagsOption,
)
from cmk.plugins.aws_v2.special_agent.hosts import TargetHost
from cmk.plugins.aws_v2.special_agent.sections.core import ResultDistributor
from cmk.plugins.aws_v2.special_agent.sections.elb import ELBSummaryGeneric
from cmk.plugins.aws_v2.special_agent.sections.elbv2 import (
    ELBv2Application,
    ELBv2ApplicationTargetGroupsHTTP,
    ELBv2ApplicationTargetGroupsLambda,
    ELBv2Limits,
    ELBv2Network,
    ELBv2TargetGroups,
)

from .agent_aws_fake_clients import (
    as_client,
    ELBDescribeTagsIB,
    ELBv2DescribeAccountLimitsIB,
    ELBv2DescribeListenersIB,
    ELBv2DescribeLoadBalancersIB,
    ELBv2DescribeRulesIB,
    ELBv2DescribeTargetGroupsIB,
    ELBv2DescribeTargetHealthIB,
    FakeCloudwatchClient,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
LOAD_BALANCER_HOSTS = {
    "LoadBalancerName-0": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-0_2f7ad708"
    ),
    "LoadBalancerName-1": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-1_593762ba"
    ),
    "LoadBalancerName-2": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-2_f02fbf86"
    ),
}

LOAD_BALANCER_TYPES = {
    "LoadBalancerName-0": "application",
    "LoadBalancerName-1": "network",
    "LoadBalancerName-2": "application",
}


def _hosts_of_type(names: Sequence[str], load_balancer_type: str) -> list[TargetHost]:
    return sorted(
        LOAD_BALANCER_HOSTS[name]
        for name in names
        if LOAD_BALANCER_TYPES[name] == load_balancer_type
    )


class Paginator:
    def paginate(self, Names: Sequence[str] | None = None) -> Iterator[Mapping[str, object]]:
        load_balancers = ELBv2DescribeLoadBalancersIB.create_instances(amount=3)
        for load_balancer in load_balancers:
            load_balancer["Type"] = LOAD_BALANCER_TYPES[load_balancer["LoadBalancerName"]]
        if Names is not None:
            load_balancers = [
                load_balancer
                for load_balancer in load_balancers
                if load_balancer["LoadBalancerName"] in Names
            ]
        yield {
            "LoadBalancers": load_balancers,
            "NextMarker": "string",
        }


class FakeELBv2Client:
    def describe_tags(self, ResourceArns: Sequence[str] | None = None) -> Mapping[str, object]:
        lbs = ELBDescribeTagsIB.create_instances(amount=3)  # 3 needed to get more than one tag each
        tagged_lbs = set(ResourceArns or []).intersection(
            {"LoadBalancerArn-0", "LoadBalancerArn-1"}
        )
        return {
            "TagDescriptions": [
                {"ResourceArn": lb["LoadBalancerArn"], "Tags": lb["Tags"]}
                for lb in lbs
                if lb["LoadBalancerArn"] in tagged_lbs
            ]
        }

    def describe_target_groups(self, LoadBalancerArn: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {
            "TargetGroups": ELBv2DescribeTargetGroupsIB.create_instances(amount=1),
            "NextMarker": "string",
        }

    def describe_listeners(self, LoadBalancerArn: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {
            "Listeners": ELBv2DescribeListenersIB.create_instances(amount=1),
            "NextMarker": "string",
        }

    def describe_rules(self, ListenerArn: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {
            "Rules": ELBv2DescribeRulesIB.create_instances(amount=1),
            "NextMarker": "string",
        }

    def describe_account_limits(self) -> Mapping[str, object]:
        return {
            "Limits": ELBv2DescribeAccountLimitsIB.create_instances(amount=1)[0]["Limits"],
            "NextMarker": "string",
        }

    def describe_target_health(self, TargetGroupArn: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {
            "TargetHealthDescriptions": ELBv2DescribeTargetHealthIB.create_instances(amount=1),
        }

    def get_paginator(self, operation_name: str) -> Paginator:
        if operation_name == "describe_load_balancers":
            return Paginator()
        raise NotImplementedError


class ELBv2SectionsOut(NamedTuple):
    elbv2_limits: ELBv2Limits
    elbv2_summary: ELBSummaryGeneric
    elbv2_target_groups: ELBv2TargetGroups
    elbv2_application: tuple[
        ELBv2Application, ELBv2ApplicationTargetGroupsHTTP, ELBv2ApplicationTargetGroupsLambda
    ]
    elbv2_network: ELBv2Network


class ELBv2Sections(Protocol):
    def __call__(
        self,
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ELBv2SectionsOut: ...


@pytest.fixture()
def get_elbv2_sections() -> ELBv2Sections:
    def _create_elbv2_sections(
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ELBv2SectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("elbv2_names", names)
        config.add_service_tags("elbv2_tags", tags)

        fake_elbv2_client = as_client(FakeELBv2Client())
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeELBv2Client shoud actually subclass ELBv2Client, etc.
        elbv2_limits = ELBv2Limits(fake_elbv2_client, region, config, distributor)
        elbv2_summary = ELBSummaryGeneric(
            fake_elbv2_client,
            region,
            config,
            distributor,
            resource="elbv2",
        )
        elbv2_target_groups = ELBv2TargetGroups(fake_elbv2_client, region, config)
        elbv2_application = ELBv2Application(fake_cloudwatch_client, region, config)
        elbv2_application_target_groups_http = ELBv2ApplicationTargetGroupsHTTP(
            fake_cloudwatch_client,
            region,
            config,
        )
        elbv2_application_target_groups_lambda = ELBv2ApplicationTargetGroupsLambda(
            fake_cloudwatch_client,
            region,
            config,
        )
        elbv2_network = ELBv2Network(fake_cloudwatch_client, region, config)

        distributor.add(elbv2_limits.name, elbv2_summary)
        distributor.add(elbv2_summary.name, elbv2_target_groups)
        distributor.add(elbv2_summary.name, elbv2_application)
        distributor.add(elbv2_summary.name, elbv2_application_target_groups_http)
        distributor.add(elbv2_summary.name, elbv2_application_target_groups_lambda)
        distributor.add(elbv2_summary.name, elbv2_network)

        return ELBv2SectionsOut(
            elbv2_limits=elbv2_limits,
            elbv2_summary=elbv2_summary,
            elbv2_target_groups=elbv2_target_groups,
            elbv2_application=(
                elbv2_application,
                elbv2_application_target_groups_http,
                elbv2_application_target_groups_lambda,
            ),
            elbv2_network=elbv2_network,
        )

    return _create_elbv2_sections


class _SectionResultLike(Protocol):
    piggyback_hostname: str
    content: Sequence[Mapping[str, str]]


def check_target_groups_results(
    piggyback_hostname: str,
    target_group_name: str,
    target_groups_results: Iterable[_SectionResultLike],
    expected_length: int,
) -> None:
    for result in target_groups_results:
        entry_found = result.piggyback_hostname == piggyback_hostname

        if entry_found:
            for metric in result.content:
                entry_found &= metric["Label"] == target_group_name

        if entry_found:
            assert len(result.content) == expected_length
            break
    else:
        pytest.fail(f"No result for {target_group_name} on {piggyback_hostname}")


class _TargetGroupInfo(TypedDict):
    TargetType: str
    TargetGroupName: str


class _ELBv2SummaryContent(TypedDict):
    Type: str
    LoadBalancerName: str
    TargetGroups: Sequence[_TargetGroupInfo]


def check_target_group_errors_results(
    elbv2_summary_content: Iterable[_ELBv2SummaryContent],
    elbv2_application_target_groups_http_results: Sequence[_SectionResultLike],
    elbv2_application_target_groups_lambda_results: Sequence[_SectionResultLike],
) -> None:
    n_elbv2_application = 0
    n_tg_lambda = 0
    n_tg_instance_ip = 0

    for elbv2 in elbv2_summary_content:
        if elbv2["Type"] == "application":
            n_elbv2_application += 1
            piggyback_hostname = LOAD_BALANCER_HOSTS[elbv2["LoadBalancerName"]]

            for target_group in elbv2["TargetGroups"]:
                if target_group["TargetType"] == "lambda":
                    n_tg_lambda += 1
                    check_target_groups_results(
                        piggyback_hostname,
                        target_group["TargetGroupName"],
                        elbv2_application_target_groups_lambda_results,
                        2,
                    )

                else:
                    n_tg_instance_ip += 1
                    check_target_groups_results(
                        piggyback_hostname,
                        target_group["TargetGroupName"],
                        elbv2_application_target_groups_http_results,
                        5,
                    )

    n_metrics_instance_ip = 0
    for result in elbv2_application_target_groups_http_results:
        n_metrics_instance_ip += len(result.content)

    n_metrics_lambda = 0
    for result in elbv2_application_target_groups_lambda_results:
        n_metrics_lambda += len(result.content)

    assert n_elbv2_application == len(elbv2_application_target_groups_http_results) + len(
        elbv2_application_target_groups_lambda_results
    )
    assert n_metrics_instance_ip == 5 * n_tg_instance_ip  # 5 metrics per target group
    assert n_metrics_lambda == 2 * n_tg_lambda  # 2 metrics per target group


elbv2_params = [
    (None, (None, None), ["LoadBalancerName-0", "LoadBalancerName-1", "LoadBalancerName-2"]),
    (None, (["FOO"], ["BAR"]), []),
    (None, (["Key-0"], ["Value-0"]), ["LoadBalancerName-0", "LoadBalancerName-1"]),
    (None, (["Key-0", "Key-0"], ["Value-0", "Bar"]), ["LoadBalancerName-0", "LoadBalancerName-1"]),
    (["LoadBalancerName-0"], (None, None), ["LoadBalancerName-0"]),
    (["LoadBalancerName-0", "Foobar"], (None, None), ["LoadBalancerName-0"]),
    (
        ["LoadBalancerName-0", "LoadBalancerName-1"],
        (None, None),
        ["LoadBalancerName-0", "LoadBalancerName-1"],
    ),
    (
        ["LoadBalancerName-0", "LoadBalancerName-2"],
        (None, None),
        ["LoadBalancerName-0", "LoadBalancerName-2"],
    ),
    (["LoadBalancerName-2"], (["FOO"], ["BAR"]), ["LoadBalancerName-2"]),
]


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_limits(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],  # noqa: ARG001
) -> None:
    elbv2_limits = get_elbv2_sections(names, tags).elbv2_limits
    elbv2_limits_results = elbv2_limits.run().results

    assert elbv2_limits.cache_interval == 300
    assert elbv2_limits.period == 600
    assert elbv2_limits.name == "elbv2_limits"
    assert len(elbv2_limits_results) == 4
    for result in elbv2_limits_results:
        if result.piggyback_hostname == ACCOUNT_HOST:
            assert len(result.content) == 3
        else:
            # Dependent on load balancer type "application" or "network" we have 2 or 4 limits
            assert len(result.content) in (2, 4)


def test_agent_aws_elbv2_limits_go_to_each_load_balancer_then_to_the_account(
    get_elbv2_sections: ELBv2Sections,
) -> None:
    elbv2_limits_results = get_elbv2_sections().elbv2_limits.run().results

    assert [result.piggyback_hostname for result in elbv2_limits_results] == [
        *LOAD_BALANCER_HOSTS.values(),
        ACCOUNT_HOST,
    ]


def test_agent_aws_elbv2_target_groups_go_to_the_host_of_their_load_balancer(
    get_elbv2_sections: ELBv2Sections,
) -> None:
    elbv2_sections = get_elbv2_sections()
    elbv2_sections.elbv2_summary.run()

    elbv2_target_groups_results = elbv2_sections.elbv2_target_groups.run().results

    assert sorted(result.piggyback_hostname for result in elbv2_target_groups_results) == sorted(
        LOAD_BALANCER_HOSTS.values()
    )


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_summary(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_summary = elbv2_sections.elbv2_summary
    elbv2_sections.elbv2_limits.run()
    elbv2_summary_results = elbv2_summary.run().results

    assert elbv2_summary.cache_interval == 300
    assert elbv2_summary.period == 600
    assert elbv2_summary.name == "elbv2_summary"

    if found_instances:
        assert len(elbv2_summary_results) == 1
        elbv2_summary_result = elbv2_summary_results[0]
        assert elbv2_summary_result.piggyback_hostname == ACCOUNT_HOST
        assert len(elbv2_summary_result.content) == len(found_instances)

    else:
        assert len(elbv2_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_target_groups(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_sections.elbv2_limits.run()
    elbv2_sections.elbv2_summary.run()
    elbv2_target_groups = elbv2_sections.elbv2_target_groups
    elbv2_target_groups_results = elbv2_target_groups.run().results

    assert elbv2_target_groups.cache_interval == 300
    assert elbv2_target_groups.period == 600
    assert elbv2_target_groups.name == "elbv2_target_groups"
    assert len(elbv2_target_groups_results) == len(found_instances)
    for result in elbv2_target_groups_results:
        assert result.piggyback_hostname != ACCOUNT_HOST


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_application(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_sections.elbv2_limits.run()
    elbv2_summary_results = elbv2_sections.elbv2_summary.run().results
    (
        elbv2_application,
        elbv2_application_target_groups_http,
        elbv2_application_target_groups_lambda,
    ) = elbv2_sections.elbv2_application
    elbv2_application_results = elbv2_application.run().results
    elbv2_application_target_groups_http_results = (
        elbv2_application_target_groups_http.run().results
    )
    elbv2_application_target_groups_lambda_results = (
        elbv2_application_target_groups_lambda.run().results
    )

    assert elbv2_application.cache_interval == 300
    assert elbv2_application.period == 600
    assert elbv2_application.name == "elbv2_application"
    assert sorted(
        result.piggyback_hostname for result in elbv2_application_results
    ) == _hosts_of_type(found_instances, "application")
    for result in elbv2_application_results:
        # 20 metrics
        assert len(result.content) == 20

    assert elbv2_application_target_groups_http.cache_interval == 300
    assert elbv2_application_target_groups_http.period == 600
    assert elbv2_application_target_groups_lambda.cache_interval == 300
    assert elbv2_application_target_groups_lambda.period == 600
    assert elbv2_application_target_groups_http.name == "elbv2_application_target_groups_http"
    assert elbv2_application_target_groups_lambda.name == "elbv2_application_target_groups_lambda"

    if len(found_instances) > 0:
        check_target_group_errors_results(
            elbv2_summary_results[0].content,
            elbv2_application_target_groups_http_results,
            elbv2_application_target_groups_lambda_results,
        )


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_network(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_sections.elbv2_limits.run()
    elbv2_sections.elbv2_summary.run()
    elbv2_network = elbv2_sections.elbv2_network
    elbv2_network_results = elbv2_network.run().results

    assert elbv2_network.cache_interval == 300
    assert elbv2_network.period == 600
    assert elbv2_network.name == "elbv2_network"
    assert sorted(result.piggyback_hostname for result in elbv2_network_results) == _hosts_of_type(
        found_instances, "network"
    )
    for result in elbv2_network_results:
        # 12 metrics
        assert len(result.content) == 12


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_summary_without_limits(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_summary = elbv2_sections.elbv2_summary
    elbv2_summary_results = elbv2_summary.run().results

    assert elbv2_summary.cache_interval == 300
    assert elbv2_summary.period == 600
    assert elbv2_summary.name == "elbv2_summary"

    if found_instances:
        assert len(elbv2_summary_results) == 1
        elbv2_summary_result = elbv2_summary_results[0]
        assert elbv2_summary_result.piggyback_hostname == ACCOUNT_HOST
        assert len(elbv2_summary_result.content) == len(found_instances)

    else:
        assert len(elbv2_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_target_groups_without_limits(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_sections.elbv2_summary.run()
    elbv2_target_groups = elbv2_sections.elbv2_target_groups
    elbv2_target_groups_results = elbv2_target_groups.run().results

    assert elbv2_target_groups.cache_interval == 300
    assert elbv2_target_groups.period == 600
    assert elbv2_target_groups.name == "elbv2_target_groups"
    assert len(elbv2_target_groups_results) == len(found_instances)
    for result in elbv2_target_groups_results:
        assert result.piggyback_hostname != ACCOUNT_HOST


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_application_without_limits(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_summary_results = elbv2_sections.elbv2_summary.run().results
    elbv2_sections.elbv2_target_groups.run()
    (
        elbv2_application,
        elbv2_application_target_groups_http,
        elbv2_application_target_groups_lambda,
    ) = elbv2_sections.elbv2_application
    elbv2_application_results = elbv2_application.run().results
    elbv2_application_target_groups_http_results = (
        elbv2_application_target_groups_http.run().results
    )
    elbv2_application_target_groups_lambda_results = (
        elbv2_application_target_groups_lambda.run().results
    )

    assert elbv2_application.cache_interval == 300
    assert elbv2_application.period == 600
    assert elbv2_application.name == "elbv2_application"
    assert sorted(
        result.piggyback_hostname for result in elbv2_application_results
    ) == _hosts_of_type(found_instances, "application")
    for result in elbv2_application_results:
        # 20 metrics
        assert len(result.content) == 20

    assert elbv2_application_target_groups_http.cache_interval == 300
    assert elbv2_application_target_groups_http.period == 600
    assert elbv2_application_target_groups_lambda.cache_interval == 300
    assert elbv2_application_target_groups_lambda.period == 600
    assert elbv2_application_target_groups_http.name == "elbv2_application_target_groups_http"
    assert elbv2_application_target_groups_lambda.name == "elbv2_application_target_groups_lambda"

    if len(found_instances) > 0:
        check_target_group_errors_results(
            elbv2_summary_results[0].content,
            elbv2_application_target_groups_http_results,
            elbv2_application_target_groups_lambda_results,
        )


@pytest.mark.parametrize("names,tags,found_instances", elbv2_params)
def test_agent_aws_elbv2_network_without_limits(
    get_elbv2_sections: ELBv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elbv2_sections = get_elbv2_sections(names, tags)
    elbv2_sections.elbv2_summary.run()
    elbv2_network = elbv2_sections.elbv2_network
    elbv2_network_results = elbv2_network.run().results

    assert elbv2_network.cache_interval == 300
    assert elbv2_network.period == 600
    assert elbv2_network.name == "elbv2_network"
    assert sorted(result.piggyback_hostname for result in elbv2_network_results) == _hosts_of_type(
        found_instances, "network"
    )
    for result in elbv2_network_results:
        # 12 metrics
        assert len(result.content) == 12


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (TagsImportPatternOption.import_all, ["Key-0", "Key-1", "Key-2"]),
        (r".*-1$", ["Key-1"]),
        (TagsImportPatternOption.ignore_all, []),
    ],
)
def test_agent_aws_elbv2_filters_tags(
    get_elbv2_sections: ELBv2Sections,
    tag_import: TagsOption,
    expected_tags: Sequence[str],
) -> None:
    sections = get_elbv2_sections(tag_import=tag_import)
    elb_summary_results = sections.elbv2_summary.run().results
    elbv2_application, _http, _lambda = sections.elbv2_application
    elbv2_results = elbv2_application.run().results

    labels = {result.piggyback_hostname: result.piggyback_host_labels for result in elbv2_results}[
        LOAD_BALANCER_HOSTS["LoadBalancerName-0"]
    ]
    assert [key for key in labels if key.startswith("cmk/aws/tag/")] == [
        f"cmk/aws/tag/{tag}" for tag in expected_tags
    ]

    for result in elb_summary_results:
        assert list(result.content[0]["TagsForCmkLabels"].keys()) == expected_tags


def test_agent_aws_elbv2_load_balancer_hosts_get_the_resource_labels(
    get_elbv2_sections: ELBv2Sections,
) -> None:
    elbv2_sections = get_elbv2_sections()
    elbv2_sections.elbv2_summary.run()
    elbv2_application, _http, _lambda = elbv2_sections.elbv2_application

    results = elbv2_application.run().results

    # The third load balancer has no tags.
    tags = {
        "cmk/aws/tag/Key-0": "Value-0",
        "cmk/aws/tag/Key-1": "Value-1",
        "cmk/aws/tag/Key-2": "Value-2",
    }
    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results} == {
        LOAD_BALANCER_HOSTS[f"LoadBalancerName-{i}"]: {
            "cmk/aws/service": "elbv2",
            "cmk/aws/name": f"LoadBalancerName-{i}",
            "cmk/aws/resource_id": f"LoadBalancerName-{i}",
            "cmk/aws/region": "region",
            "cmk/aws/arn": f"LoadBalancerArn-{i}",
            **(tags if i < 2 else {}),
        }
        for i in range(3)
        if LOAD_BALANCER_TYPES[f"LoadBalancerName-{i}"] == "application"
    }
