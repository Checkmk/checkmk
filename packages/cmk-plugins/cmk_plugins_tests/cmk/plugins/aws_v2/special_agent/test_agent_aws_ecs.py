#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Iterator, Mapping, Sequence
from typing import Final, Protocol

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
    AWSRegionLimit,
    AWSSectionResult,
    AWSSectionResults,
    ResultDistributor,
    ServiceQuotas,
)
from cmk.plugins.aws_v2.special_agent.sections.ecs import ECS, ECSLimits, ECSSummary, StatusEnum

from .agent_aws_fake_clients import as_client, FakeCloudwatchClient, FakeServiceQuotasClient

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
CLUSTER_HOSTS = {
    "cluster-test1": TargetHost("aws_ecs_cluster_cluster-test1_7305cef9"),
    "cluster-test2": TargetHost("aws_ecs_cluster_cluster-test2_33d31150"),
    "cluster-test3": TargetHost("aws_ecs_cluster_cluster-test3_b79f5bd9"),
}

CLUSTERS_CLIENT_RESPONSE1: Final[Sequence[Mapping[str, object]]] = [
    {
        "clusterArn": "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1",
        "clusterName": "cluster-test1",
        "status": "ACTIVE",
        "registeredContainerInstancesCount": 1,
        "runningTasksCount": 1,
        "pendingTasksCount": 0,
        "activeServicesCount": 1,
        "statistics": [],
        "tags": [
            {"key": "tag1", "value": "true"},
            {"key": "tag2", "value": "2"},
        ],
        "settings": [],
        "capacityProviders": [],
        "defaultCapacityProviderStrategy": [],
    },
    {
        "clusterArn": "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2",
        "clusterName": "cluster-test2",
        "status": "PROVISIONING",
        "registeredContainerInstancesCount": 2,
        "runningTasksCount": 2,
        "pendingTasksCount": 0,
        "activeServicesCount": 0,
        "statistics": [],
        "tags": [
            {"key": "tag1", "value": "false"},
            {"key": "tag3", "value": "my_tag"},
        ],
        "settings": [],
        "capacityProviders": [],
        "defaultCapacityProviderStrategy": [],
    },
]

CLUSTERS_CLIENT_RESPONSE2: Final[Sequence[Mapping[str, object]]] = [
    {
        "clusterArn": "arn:aws:ecs:us-east-1:710145618632:cluster/cluster-test3",
        "clusterName": "cluster-test3",
        "status": "ACTIVE",
        "registeredContainerInstancesCount": 10,
        "runningTasksCount": 20,
        "pendingTasksCount": 0,
        "activeServicesCount": 5,
        "statistics": [],
        "tags": [],
        "settings": [],
        "capacityProviders": ["provider1", "provider2"],
        "defaultCapacityProviderStrategy": [],
    },
]


class Paginator:
    def paginate(self) -> Iterator[Mapping[str, object]]:
        yield {
            "clusterArns": [
                "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1",
                "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2",
                "arn:aws:ecs:us-east-1:710145618632:cluster/cluster-test3",
            ],
            "ResponseMetadata": {
                "RequestId": "b41eb800-1cba-400a-9a44-7a0d85536500",
                "HTTPStatusCode": 200,
                "HTTPHeaders": {
                    "x-amzn-requestid": "b41eb800-1cba-400a-9a44-7a0d85536500",
                    "content-type": "application/x-amz-json-1.1",
                    "content-length": "81",
                    "date": "Mon, 10 Oct 2022 15:47:29 GMT",
                },
                "RetryAttempts": 0,
            },
        }


class FakeECSClient:
    def __init__(self, client_response: Sequence[Mapping[str, object]]) -> None:
        self.client_response = client_response

    def get_paginator(self, function: str) -> Paginator:
        assert function == "list_clusters"

        return Paginator()

    def describe_clusters(
        self,
        clusters: Sequence[str] = "default",
        include: Sequence[str] | None = None,  # noqa: ARG002
    ) -> object:
        return {
            "clusters": [
                c
                for c in self.client_response
                if c["clusterArn"] in clusters or c["clusterName"] in clusters
            ],
            "failures": [],
            "ResponseMetadata": {
                "RequestId": "c8f6fd01-3b15-423f-821c-1607d8f23b74",
                "HTTPStatusCode": 200,
                "HTTPHeaders": {
                    "x-amzn-requestid": "c8f6fd01-3b15-423f-821c-1607d8f23b74",
                    "content-type": "application/x-amz-json-1.1",
                    "content-length": "441",
                    "date": "Mon, 10 Oct 2022 15:49:53 GMT",
                },
                "RetryAttempts": 0,
            },
        }


class EmptyPaginator:
    def paginate(self) -> Iterator[Mapping[str, object]]:
        yield {"clusterArns": []}


class FakeEmptyECSClient:
    def __init__(self) -> None:
        self.cluster_listings = 0

    def get_paginator(self, function: str) -> EmptyPaginator:
        assert function == "list_clusters"
        self.cluster_listings += 1
        return EmptyPaginator()


def test_ecs_summary_does_not_list_clusters_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("ecs_names", None)
    config.add_service_tags("ecs_tags", (None, None))
    client = FakeEmptyECSClient()
    distributor = ResultDistributor()
    ecs_limits = ECSLimits(
        as_client(client),
        "region",
        config,
        distributor,
        as_client(FakeServiceQuotasClient()),
    )
    ecs_summary = ECSSummary(as_client(client), "region", config, distributor)
    distributor.add(ecs_limits.name, ecs_summary)

    ecs_limits.run()
    ecs_summary.run()

    assert client.cluster_listings == 1


class PageSizeRecordingQuotaClient:
    def __init__(self) -> None:
        self.page_sizes: list[object] = []

    def get_paginator(self, operation_name: str) -> PageSizeRecordingQuotaClient:
        assert operation_name == "list_service_quotas"
        return self

    def paginate(
        self, ServiceCode: str, PaginationConfig: Mapping[str, object]
    ) -> Iterator[Mapping[str, object]]:
        assert ServiceCode == "ecs"
        self.page_sizes.append(PaginationConfig["PageSize"])
        yield {"Quotas": []}


def test_ecs_limits_ask_for_100_quotas_per_page() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("ecs_names", None)
    config.add_service_tags("ecs_tags", (None, None))
    quota_client = PageSizeRecordingQuotaClient()
    ecs_limits = ECSLimits(
        as_client(FakeEmptyECSClient()),
        "region",
        config,
        None,
        as_client(quota_client),
    )

    ecs_limits.run()

    assert quota_client.page_sizes == [100]


def test_ecs_limits_use_the_stored_quotas() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("ecs_names", None)
    config.add_service_tags("ecs_tags", (None, None))
    ServiceQuotas(as_client(PageSizeRecordingQuotaClient()), config, "region", "ecs").get(
        use_cache=True
    )
    quota_client = PageSizeRecordingQuotaClient()
    ecs_limits = ECSLimits(
        as_client(FakeEmptyECSClient()),
        "region",
        config,
        None,
        as_client(quota_client),
    )

    ecs_limits.run(use_cache=True)

    assert not quota_client.page_sizes


ECSSectionsOut = tuple[ECSLimits, ECSSummary, ECS]


class ECSSections(Protocol):
    def __call__(
        self,
        names: Sequence[str] | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ECSSectionsOut: ...


@pytest.fixture()
def get_ecs_sections() -> ECSSections:
    def _create_ecs_sections(
        names: Sequence[str] | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> ECSSectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("ecs_names", names)
        config.add_service_tags("ecs_tags", tags)
        fake_ecs_client1 = as_client(FakeECSClient(CLUSTERS_CLIENT_RESPONSE1))
        fake_ecs_client2 = as_client(FakeECSClient(CLUSTERS_CLIENT_RESPONSE2))
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())
        fake_quota_client = as_client(FakeServiceQuotasClient())

        distributor = ResultDistributor()

        # TODO: FakeECSClient shoud actually subclass ECSClient, etc.
        ecs_limits = ECSLimits(fake_ecs_client2, region, config, distributor, fake_quota_client)
        ecs_summary = ECSSummary(fake_ecs_client1, region, config, distributor)
        ecs = ECS(fake_cloudwatch_client, region, config)

        distributor.add(ecs_limits.name, ecs_summary)
        distributor.add(ecs_summary.name, ecs)
        return ecs_limits, ecs_summary, ecs

    return _create_ecs_sections


CLUSTER1: Final[object] = {
    "activeServicesCount": 1,
    "capacityProviders": [],
    "clusterArn": "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1",
    "clusterName": "cluster-test1",
    "registeredContainerInstancesCount": 1,
    "status": StatusEnum.active,
    "tags": [{"Key": "tag1", "Value": "true"}, {"Key": "tag2", "Value": "2"}],
    "TagsForCmkLabels": {"tag1": "true", "tag2": "2"},
}

CLUSTER2: Final[object] = {
    "activeServicesCount": 0,
    "capacityProviders": [],
    "clusterArn": "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2",
    "clusterName": "cluster-test2",
    "registeredContainerInstancesCount": 2,
    "status": StatusEnum.provisioning,
    "tags": [{"Key": "tag1", "Value": "false"}, {"Key": "tag3", "Value": "my_tag"}],
    "TagsForCmkLabels": {"tag1": "false", "tag3": "my_tag"},
}

CLUSTER3: Final[object] = {
    "activeServicesCount": 5,
    "capacityProviders": ["provider1", "provider2"],
    "clusterArn": "arn:aws:ecs:us-east-1:710145618632:cluster/cluster-test3",
    "clusterName": "cluster-test3",
    "registeredContainerInstancesCount": 10,
    "status": StatusEnum.active,
    "tags": [],
    "TagsForCmkLabels": {},
}

CLUSTER3_HOST = CLUSTER_HOSTS["cluster-test3"]

ACCOUNT_LIMITS = [
    AWSRegionLimit(
        key="clusters",
        title="Clusters",
        limit=10000,
        amount=1,
        region="region",
    ),
]

CLUSTER3_LIMITS = [
    AWSRegionLimit(
        key="capacity_providers",
        title="Capacity providers",
        limit=10,
        amount=2,
        region="region",
    ),
    AWSRegionLimit(
        key="container_instances",
        title="Container instances",
        limit=20,
        amount=10,
        region="region",
    ),
    AWSRegionLimit(
        key="services",
        title="Services",
        limit=5000,
        amount=5,
        region="region",
    ),
]

CLUSTER3_DEFAULT_LIMITS = [
    AWSRegionLimit(
        key="capacity_providers",
        title="Capacity providers",
        limit=10,
        amount=2,
        region="region",
    ),
    AWSRegionLimit(
        key="container_instances",
        title="Container instances",
        limit=5000,
        amount=10,
        region="region",
    ),
    AWSRegionLimit(
        key="services",
        title="Services",
        limit=5000,
        amount=5,
        region="region",
    ),
]


def _limits_by_host(results: AWSSectionResults) -> Mapping[TargetHost, object]:
    return {result.piggyback_hostname: result.content for result in results.results}


def test_agent_aws_ecs_limits(
    get_ecs_sections: ECSSections,
) -> None:
    ecs_limits, _ecs_summary, _ecs = get_ecs_sections(None, (None, None))

    assert ecs_limits.cache_interval == 300
    assert ecs_limits.period == 600
    assert ecs_limits.name == "ecs_limits"

    assert _limits_by_host(ecs_limits.run()) == {
        ACCOUNT_HOST: ACCOUNT_LIMITS,
        CLUSTER3_HOST: CLUSTER3_LIMITS,
    }


@pytest.mark.usefixtures("get_ecs_sections")
def test_agent_aws_ecs_limits_without_quota_client() -> None:
    region = "region"
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("ecs_names", None)
    config.add_service_tags("ecs_tags", (None, None))
    fake_ecs_client = as_client(FakeECSClient(CLUSTERS_CLIENT_RESPONSE2))

    # TODO: FakeECSClient shoud actually subclass ECSClient, etc.
    ecs_limits = ECSLimits(fake_ecs_client, region, config)

    assert ecs_limits.cache_interval == 300
    assert ecs_limits.period == 600
    assert ecs_limits.name == "ecs_limits"

    assert _limits_by_host(ecs_limits.run()) == {
        ACCOUNT_HOST: ACCOUNT_LIMITS,
        CLUSTER3_HOST: CLUSTER3_DEFAULT_LIMITS,
    }


@pytest.mark.parametrize(
    "names, tags",
    [
        pytest.param(["cluster-test1"], (None, None), id="other name"),
        pytest.param(None, (["tag1"], ["true"]), id="other tag"),
    ],
)
def test_agent_aws_ecs_limits_skip_clusters_the_rule_does_not_select(
    get_ecs_sections: ECSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
) -> None:
    ecs_limits, _ecs_summary, _ecs = get_ecs_sections(names, tags)

    assert _limits_by_host(ecs_limits.run()) == {ACCOUNT_HOST: ACCOUNT_LIMITS}


@pytest.mark.parametrize(
    "names, tags, expected_content",
    [
        (
            None,
            (None, None),
            [CLUSTER3],
        ),
        (
            ["cluster-test3"],
            (None, None),
            [CLUSTER3],
        ),
    ],
)
def test_agent_aws_ecs_summary(
    get_ecs_sections: ECSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    expected_content: Sequence[object],
) -> None:
    ecs_limits, ecs_summary, _ecs = get_ecs_sections(names, tags)

    assert ecs_summary.cache_interval == 300
    assert ecs_summary.period == 600
    assert ecs_summary.name == "ecs_summary"

    ecs_limits.run()

    results = ecs_summary.run()
    assert len(results.results) == 1
    result = results.results[0]
    assert isinstance(result, AWSSectionResult)
    assert result.content == expected_content


@pytest.mark.parametrize(
    "names, tags, expected_content",
    [
        (
            None,
            (None, None),
            [CLUSTER1, CLUSTER2],
        ),
        (
            ["cluster-test1"],
            (None, None),
            [CLUSTER1],
        ),
        (
            None,
            (["tag1"], ["false"]),
            [CLUSTER2],
        ),
        (
            None,
            (["tag1", "tag2"], ["true", "2"]),
            [CLUSTER1],
        ),
    ],
)
def test_agent_aws_ecs_summary_without_colleague_content(
    get_ecs_sections: ECSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    expected_content: Sequence[object],
) -> None:
    _ecs_limits, ecs_summary, _ecs = get_ecs_sections(names, tags)

    assert ecs_summary.cache_interval == 300
    assert ecs_summary.period == 600
    assert ecs_summary.name == "ecs_summary"

    results = ecs_summary.run()
    assert len(results.results) == 1
    result = results.results[0]
    assert isinstance(result, AWSSectionResult)
    assert result.content == expected_content


@pytest.mark.parametrize(
    "names, tags, expected_content",
    [
        (
            ["cluster-test1"],
            (None, None),
            [
                {
                    "Id": "id_0_CPUUtilization",
                    "Label": "cluster-test1",
                    "Messages": [{"Code": "string1", "Value": "string1"}],
                    "StatusCode": "'Complete' | 'InternalError' | 'PartialData'",
                    "Timestamps": ["1970-01-01"],
                    "Values": [(123.0, None)],
                },
                {
                    "Id": "id_0_CPUReservation",
                    "Label": "cluster-test1",
                    "Messages": [{"Code": "string1", "Value": "string1"}],
                    "StatusCode": "'Complete' | 'InternalError' | 'PartialData'",
                    "Timestamps": ["1970-01-01"],
                    "Values": [(123.0, None)],
                },
                {
                    "Id": "id_0_MemoryUtilization",
                    "Label": "cluster-test1",
                    "Messages": [{"Code": "string1", "Value": "string1"}],
                    "StatusCode": "'Complete' | 'InternalError' | 'PartialData'",
                    "Timestamps": ["1970-01-01"],
                    "Values": [(123.0, None)],
                },
                {
                    "Id": "id_0_MemoryReservation",
                    "Label": "cluster-test1",
                    "Messages": [{"Code": "string1", "Value": "string1"}],
                    "StatusCode": "'Complete' | 'InternalError' | 'PartialData'",
                    "Timestamps": ["1970-01-01"],
                    "Values": [(123.0, None)],
                },
            ],
        )
    ],
)
def test_agent_aws_ecs(
    get_ecs_sections: ECSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    expected_content: Sequence[object],
) -> None:
    _ecs_limits, ecs_summary, ecs = get_ecs_sections(names, tags)

    assert ecs.cache_interval == 300
    assert ecs.period == 600
    assert ecs.name == "ecs"

    ecs_summary.run()

    results = ecs.run()
    assert len(results.results) == 1
    result = results.results[0]
    assert isinstance(result, AWSSectionResult)
    assert result.content == expected_content


def test_agent_aws_ecs_without_colleague_content(get_ecs_sections: ECSSections) -> None:
    _ecs_limits, _ecs_summary, ecs = get_ecs_sections(None, (None, None))

    results = ecs.run()
    assert isinstance(results, AWSSectionResults)
    assert results.results == []


def test_agent_aws_ecs_metrics_go_to_the_host_of_their_cluster(
    get_ecs_sections: ECSSections,
) -> None:
    _ecs_limits, ecs_summary, ecs = get_ecs_sections(None, (None, None))
    ecs_summary.run()

    results = ecs.run().results

    assert {
        result.piggyback_hostname: {row["Label"] for row in result.content} for result in results
    } == {CLUSTER_HOSTS[name]: {name} for name in ("cluster-test1", "cluster-test2")}


def test_agent_aws_ecs_cluster_hosts_get_the_resource_labels(
    get_ecs_sections: ECSSections,
) -> None:
    _ecs_limits, ecs_summary, ecs = get_ecs_sections(None, (None, None))
    ecs_summary.run()

    results = ecs.run().results

    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results} == {
        CLUSTER_HOSTS["cluster-test1"]: {
            "cmk/aws/service": "ecs",
            "cmk/aws/name": "cluster-test1",
            "cmk/aws/resource_id": "cluster-test1",
            "cmk/aws/region": "region",
            "cmk/aws/arn": "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1",
            "cmk/aws/tag/tag1": "true",
            "cmk/aws/tag/tag2": "2",
        },
        CLUSTER_HOSTS["cluster-test2"]: {
            "cmk/aws/service": "ecs",
            "cmk/aws/name": "cluster-test2",
            "cmk/aws/resource_id": "cluster-test2",
            "cmk/aws/region": "region",
            "cmk/aws/arn": "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2",
            "cmk/aws/tag/tag1": "false",
            "cmk/aws/tag/tag3": "my_tag",
        },
    }


def test_agent_aws_ecs_summary_stays_on_the_account_host(
    get_ecs_sections: ECSSections,
) -> None:
    ecs_limits, ecs_summary, _ecs = get_ecs_sections(None, (None, None))
    ecs_limits.run()

    assert {result.piggyback_hostname for result in ecs_summary.run().results} == {ACCOUNT_HOST}


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (
            TagsImportPatternOption.import_all,
            {
                "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1": [
                    "tag1",
                    "tag2",
                ],
                "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2": [
                    "tag1",
                    "tag3",
                ],
            },
        ),
        (
            r".*3$",
            {
                "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1": [],
                "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2": [
                    "tag3",
                ],
            },
        ),
        (
            TagsImportPatternOption.ignore_all,
            {
                "arn:aws:ecs:us-east-1:710145618630:cluster/cluster-test1": [],
                "arn:aws:ecs:us-east-1:710145618631:cluster/cluster-test2": [],
            },
        ),
    ],
)
def test_agent_aws_ecs_summary_filters_tags(
    get_ecs_sections: ECSSections,
    tag_import: TagsOption,
    expected_tags: dict[str, Sequence[str]],
) -> None:
    _ecs_limits, ecs_summary, _ecs = get_ecs_sections(None, (None, None), tag_import)
    ecs_summary_results = ecs_summary.run().results
    ecs_summary_result = ecs_summary_results[0]

    assert len(ecs_summary_result.content) == 2

    for result in ecs_summary_result.content:
        assert list(result["TagsForCmkLabels"].keys()) == expected_tags[result["clusterArn"]]
