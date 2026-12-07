#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Iterator, Mapping, Sequence
from types import SimpleNamespace
from typing import Protocol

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
from cmk.plugins.aws_v2.special_agent.sections.core import (
    AWSColleagueContents,
    ResultDistributor,
)
from cmk.plugins.aws_v2.special_agent.sections.elb import (
    ELB,
    ELBHealth,
    ELBLimits,
    ELBSummaryGeneric,
)

from .agent_aws_fake_clients import (
    as_client,
    ELBDescribeAccountLimitsIB,
    ELBDescribeInstanceHealthIB,
    ELBDescribeLoadBalancersIB,
    ELBDescribeTagsIB,
    FakeCloudwatchClient,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
LOAD_BALANCER_HOSTS = {
    "LoadBalancerName-0": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-0_fd0af55f"
    ),
    "LoadBalancerName-1": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-1_31b3c73e"
    ),
    "LoadBalancerName-2": TargetHost(
        "aws_elasticloadbalancing_loadbalancer_LoadBalancerName-2_af6db882"
    ),
}


class Paginator:
    def paginate(
        self, LoadBalancerNames: Sequence[str] | None = None
    ) -> Iterator[Mapping[str, object]]:
        load_balancers = ELBDescribeLoadBalancersIB.create_instances(amount=3)
        if LoadBalancerNames is not None:
            load_balancers = [
                load_balancer
                for load_balancer in load_balancers
                if load_balancer["LoadBalancerName"] in LoadBalancerNames
            ]
        yield {
            "LoadBalancerDescriptions": load_balancers,
            "NextMarker": "string",
        }


class FakeELBClient:
    meta = SimpleNamespace(partition="aws")

    def describe_account_limits(self) -> Mapping[str, object]:
        return {
            "Limits": ELBDescribeAccountLimitsIB.create_instances(amount=1)[0]["Limits"],
            "NextMarker": "string",
        }

    def describe_tags(self, LoadBalancerNames: Sequence[str] | None = None) -> Mapping[str, object]:
        lbs = ELBDescribeTagsIB.create_instances(amount=3)  # 3 needed to get more than one tag each
        tagged_lbs = set(LoadBalancerNames or []).intersection(
            {"LoadBalancerName-0", "LoadBalancerName-1"}
        )
        return {"TagDescriptions": [lb for lb in lbs if lb["LoadBalancerName"] in tagged_lbs]}

    def describe_instance_health(self, LoadBalancerName: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"InstanceStates": ELBDescribeInstanceHealthIB.create_instances(amount=1)}

    def get_paginator(self, operation_name: str) -> Paginator:
        if operation_name == "describe_load_balancers":
            return Paginator()
        raise NotImplementedError


class EmptyPaginator:
    def paginate(self, **kwargs: object) -> Iterator[Mapping[str, object]]:  # noqa: ARG002
        yield {"LoadBalancerDescriptions": []}


class FakeEmptyELBClient:
    def __init__(self) -> None:
        self.paginated_operations: list[str] = []

    def describe_account_limits(self) -> Mapping[str, object]:
        return FakeELBClient().describe_account_limits()

    def get_paginator(self, operation_name: str) -> EmptyPaginator:
        self.paginated_operations.append(operation_name)
        return EmptyPaginator()


def test_elb_summary_does_not_describe_load_balancers_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("elb_names", None)
    config.add_service_tags("elb_tags", (None, None))
    client = FakeEmptyELBClient()
    distributor = ResultDistributor()
    elb_limits = ELBLimits(as_client(client), "region", config, distributor)
    elb_summary = ELBSummaryGeneric(
        as_client(client), "region", config, distributor, resource="elb"
    )
    distributor.add(elb_limits.name, elb_summary)

    elb_limits.run()
    elb_summary.run()

    assert client.paginated_operations.count("describe_load_balancers") == 1


class LoadBalancersPaginator:
    def __init__(self, load_balancers: Sequence[Mapping[str, object]]) -> None:
        self._load_balancers = load_balancers

    def paginate(self, **kwargs: object) -> Iterator[Mapping[str, object]]:  # noqa: ARG002
        yield {"LoadBalancerDescriptions": self._load_balancers}


class FakeManyELBClient:
    meta = SimpleNamespace(partition="aws")

    def __init__(self, amount: int) -> None:
        self._load_balancers = ELBDescribeLoadBalancersIB.create_instances(amount=amount)
        self.tag_request_sizes: list[int] = []

    def get_paginator(self, operation_name: str) -> LoadBalancersPaginator:
        assert operation_name == "describe_load_balancers"
        return LoadBalancersPaginator(self._load_balancers)

    def describe_tags(self, LoadBalancerNames: Sequence[str]) -> Mapping[str, object]:
        self.tag_request_sizes.append(len(LoadBalancerNames))
        return {
            "TagDescriptions": [
                {"LoadBalancerName": name, "Tags": [{"Key": "name", "Value": name}]}
                for name in LoadBalancerNames
            ]
        }


def test_elb_summary_fetches_the_tags_of_20_load_balancers_per_request() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("elb_names", None)
    config.add_service_tags("elb_tags", (None, None))
    client = FakeManyELBClient(amount=45)
    elb_summary = ELBSummaryGeneric(as_client(client), "region", config, resource="elb")

    load_balancers = elb_summary.get_live_data(AWSColleagueContents(None, 0.0))

    assert client.tag_request_sizes == [20, 20, 5]
    assert all(lb["TagsForCmkLabels"] == {"name": lb["LoadBalancerName"]} for lb in load_balancers)
    assert len(load_balancers) == 45


ELBSectionsOut = tuple[ELBLimits, ELBSummaryGeneric, ELBHealth, ELB]


class ELBSections(Protocol):
    def __call__(
        self,
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ELBSectionsOut: ...


@pytest.fixture()
def get_elb_sections() -> ELBSections:
    def _create_elb_sections(
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ELBSectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("elb_names", names)
        config.add_service_tags("elb_tags", tags)

        fake_elb_client = as_client(FakeELBClient())
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeELBClient shoud actually subclass ELBClient.
        elb_limits = ELBLimits(fake_elb_client, region, config, distributor)
        elb_summary = ELBSummaryGeneric(
            fake_elb_client,
            region,
            config,
            distributor,
            resource="elb",
        )
        elb_health = ELBHealth(fake_elb_client, region, config)
        elb = ELB(fake_cloudwatch_client, region, config)

        distributor.add(elb_limits.name, elb_summary)
        distributor.add(elb_summary.name, elb_health)
        distributor.add(elb_summary.name, elb)
        return elb_limits, elb_summary, elb_health, elb

    return _create_elb_sections


elb_params = [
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


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_limits(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],  # noqa: ARG001
) -> None:
    elb_limits, _elb_summary, _elb_health, _elb = get_elb_sections(names, tags)
    elb_limits_results = elb_limits.run().results

    assert elb_limits.cache_interval == 300
    assert elb_limits.period == 600
    assert elb_limits.name == "elb_limits"
    assert len(elb_limits_results) == 4
    for result in elb_limits_results:
        if result.piggyback_hostname == ACCOUNT_HOST:
            assert len(result.content) == 1
        else:
            assert len(result.content) == 2


def test_agent_aws_elb_limits_go_to_the_account_first_then_to_each_load_balancer(
    get_elb_sections: ELBSections,
) -> None:
    elb_limits, _elb_summary, _elb_health, _elb = get_elb_sections()

    elb_limits_results = elb_limits.run().results

    assert [result.piggyback_hostname for result in elb_limits_results] == [
        ACCOUNT_HOST,
        *LOAD_BALANCER_HOSTS.values(),
    ]


def test_agent_aws_elb_metrics_go_to_the_host_of_their_load_balancer(
    get_elb_sections: ELBSections,
) -> None:
    _elb_limits, elb_summary, _elb_health, elb = get_elb_sections()
    elb_summary.run()

    elb_results = elb.run().results

    assert sorted(result.piggyback_hostname for result in elb_results) == sorted(
        LOAD_BALANCER_HOSTS.values()
    )


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_summary(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elb_limits, elb_summary, _elb_health, _elb = get_elb_sections(names, tags)
    _elb_limits_results = elb_limits.run().results
    elb_summary_results = elb_summary.run().results

    assert elb_summary.cache_interval == 300
    assert elb_summary.period == 600
    assert elb_summary.name == "elb_summary"

    if found_instances:
        assert len(elb_summary_results) == 1
        elb_summary_result = elb_summary_results[0]
        assert elb_summary_result.piggyback_hostname == ACCOUNT_HOST
        assert len(elb_summary_result.content) == len(found_instances)

    else:
        assert len(elb_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_health(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elb_limits, elb_summary, elb_health, _elb = get_elb_sections(names, tags)
    _elb_limits_results = elb_limits.run().results
    _elb_summary_results = elb_summary.run().results
    elb_health_results = elb_health.run().results

    assert elb_health.cache_interval == 300
    assert elb_health.period == 600
    assert elb_health.name == "elb_health"
    assert len(elb_health_results) == len(found_instances)
    for result in elb_health_results:
        assert result.piggyback_hostname != ACCOUNT_HOST


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    elb_limits, elb_summary, _elb_health, elb = get_elb_sections(names, tags)
    _elb_limits_results = elb_limits.run().results
    _elb_summary_results = elb_summary.run().results
    elb_results = elb.run().results

    assert elb.cache_interval == 300
    assert elb.period == 600
    assert elb.name == "elb"
    assert len(elb_results) == len(found_instances)
    for result in elb_results:
        assert result.piggyback_hostname != ACCOUNT_HOST
        # 13 metrics
        assert len(result.content) == 13


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_summary_without_limits(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    _elb_limits, elb_summary, _elb_health, _elb = get_elb_sections(names, tags)
    elb_summary_results = elb_summary.run().results

    assert elb_summary.cache_interval == 300
    assert elb_summary.period == 600
    assert elb_summary.name == "elb_summary"

    if found_instances:
        assert len(elb_summary_results) == 1
        elb_summary_result = elb_summary_results[0]
        assert elb_summary_result.piggyback_hostname == ACCOUNT_HOST
        assert len(elb_summary_result.content) == len(found_instances)

    else:
        assert len(elb_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_health_without_limits(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    _elb_limits, elb_summary, elb_health, _elb = get_elb_sections(names, tags)
    _elb_summary_results = elb_summary.run().results
    elb_health_results = elb_health.run().results

    assert elb_health.cache_interval == 300
    assert elb_health.period == 600
    assert elb_health.name == "elb_health"
    assert len(elb_health_results) == len(found_instances)
    for result in elb_health_results:
        assert result.piggyback_hostname != ACCOUNT_HOST


@pytest.mark.parametrize("names,tags,found_instances", elb_params)
def test_agent_aws_elb_without_limits(
    get_elb_sections: ELBSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    _elb_limits, elb_summary, _elb_health, elb = get_elb_sections(names, tags)
    _elb_summary_results = elb_summary.run().results
    elb_results = elb.run().results

    assert elb.cache_interval == 300
    assert elb.period == 600
    assert elb.name == "elb"
    assert len(elb_results) == len(found_instances)
    for result in elb_results:
        assert result.piggyback_hostname != ACCOUNT_HOST
        # 13 metrics
        assert len(result.content) == 13


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (TagsImportPatternOption.import_all, ["Key-0", "Key-1", "Key-2"]),
        (r".*-1$", ["Key-1"]),
        (TagsImportPatternOption.ignore_all, []),
    ],
)
def test_agent_aws_elb_filters_tags(
    get_elb_sections: ELBSections,
    tag_import: TagsOption,
    expected_tags: Sequence[str],
) -> None:
    _elb_limits, elb_summary, _elb_health, elb = get_elb_sections(tag_import=tag_import)
    elb_summary_results = elb_summary.run().results
    elb_results = elb.run().results

    labels = {result.piggyback_hostname: result.piggyback_host_labels for result in elb_results}[
        LOAD_BALANCER_HOSTS["LoadBalancerName-0"]
    ]
    assert [key for key in labels if key.startswith("cmk/aws/tag/")] == [
        f"cmk/aws/tag/{tag}" for tag in expected_tags
    ]

    for result in elb_summary_results:
        assert list(result.content[0]["TagsForCmkLabels"].keys()) == expected_tags


def test_agent_aws_elb_load_balancer_hosts_get_the_resource_labels(
    get_elb_sections: ELBSections,
) -> None:
    _elb_limits, elb_summary, _elb_health, elb = get_elb_sections()
    elb_summary.run()

    results = elb.run().results

    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results}[
        LOAD_BALANCER_HOSTS["LoadBalancerName-0"]
    ] == {
        "cmk/aws/service": "elb",
        "cmk/aws/name": "LoadBalancerName-0",
        "cmk/aws/resource_id": "LoadBalancerName-0",
        "cmk/aws/region": "region",
        "cmk/aws/tag/Key-0": "Value-0",
        "cmk/aws/tag/Key-1": "Value-1",
        "cmk/aws/tag/Key-2": "Value-2",
    }
