#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

from argparse import Namespace as Args
from collections.abc import Iterable, Iterator, Mapping, Sequence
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
from cmk.plugins.aws_v2.special_agent.sections.core import AWSRegionLimit, ResultDistributor
from cmk.plugins.aws_v2.special_agent.sections.sns import (
    SNS,
    SNSLimits,
    SNSSMS,
    SNSSummary,
    SNSTopicCloudwatch,
    SNSTopicsFetcher,
)

from .agent_aws_fake_clients import (
    as_client,
    FakeCloudwatchClient,
    SNSListSubscriptionsIB,
    SNSListTopicsIB,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
TOPIC_HOSTS = {
    "TopicName-0": TargetHost("aws_sns_topic_TopicName-0_03d3aaa9"),
    "TopicName-1": TargetHost("aws_sns_topic_TopicName-1_05451e70"),
    "TopicName-2": TargetHost("aws_sns_topic_TopicName-2_b3fd5a92"),
    "TopicName-3.fifo": TargetHost("aws_sns_topic_TopicName-3.fifo_67b914e1"),
    "TopicName-4.fifo": TargetHost("aws_sns_topic_TopicName-4.fifo_4103d7b5"),
}

ALL_TOPICS = {
    "TopicName-0 [eu-west-1]",
    "TopicName-1 [eu-west-1]",
    "TopicName-2 [eu-west-1]",
    "TopicName-3.fifo [eu-west-1]",
    "TopicName-4.fifo [eu-west-1]",
}

TAGGING_PAGINATOR_RESULT = {
    "PaginationToken": "",
    "ResourceTagMappingList": [
        {
            "ResourceARN": "arn:aws:sns:eu-west-1:710145618630:TopicName-3.fifo",
            "Tags": [
                {"Key": "test-tag-key-0", "Value": "test-tag-value-0"},
                {"Key": "test-tag-key-1", "Value": "test-tag-value-1"},
            ],
        }
    ],
    "ResponseMetadata": {
        "RequestId": "f8ddd3c3-9657-4de5-a3e4-d997eddabec3",
        "HTTPStatusCode": 200,
        "HTTPHeaders": {
            "x-amzn-requestid": "f8ddd3c3-9657-4de5-a3e4-d997eddabec3",
            "content-type": "application/x-amz-json-1.1",
            "content-length": "164",
            "date": "Tue, 27 Dec 2022 16:50:02 GMT",
        },
        "RetryAttempts": 0,
    },
}


class PaginatorTopics:
    def __init__(self, topics: Sequence[Mapping]) -> None:
        self._topics = topics

    def paginate(self) -> Iterable[Mapping]:
        yield {
            "Topics": self._topics,
        }


class PaginatorSubscriptions:
    def __init__(self, subscriptions: Sequence[Mapping]) -> None:
        self._subscriptions = subscriptions

    def paginate(self) -> Iterable[Mapping]:
        yield {
            "Subscriptions": self._subscriptions,
        }


class TaggingPaginator:
    def paginate(self, *args: object, **kwargs: object) -> Iterator[Mapping[str, object]]:  # noqa: ARG002
        yield TAGGING_PAGINATOR_RESULT


class FakeTaggingClient:
    def get_paginator(self, operation_name: str) -> TaggingPaginator:
        if operation_name == "get_resources":
            return TaggingPaginator()
        raise NotImplementedError


class FakeSNSClient:
    def __init__(self, n_std_topics: int, n_fifo_topics: int, n_subs: int) -> None:
        self._topics = SNSListTopicsIB.create_instances(amount=n_std_topics + n_fifo_topics)
        for idx in range(n_fifo_topics):
            self._topics[-(idx + 1)]["TopicArn"] += ".fifo"
        self._subscriptions = SNSListSubscriptionsIB.create_instances(amount=n_subs)
        self.paginated_operations: list[str] = []

    def get_paginator(self, operation_name: str) -> PaginatorTopics | PaginatorSubscriptions:
        self.paginated_operations.append(operation_name)
        if operation_name == "list_topics":
            return PaginatorTopics(self._topics)
        if operation_name == "list_subscriptions":
            return PaginatorSubscriptions(self._subscriptions)
        raise NotImplementedError


def _create_sns_limits(
    n_std_topics: int, n_fifo_topics: int, n_subs: int, account_id: str = "123456789012"
) -> SNSLimits:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account(account_id)
    config.add_single_service_config("sns_names", [])
    config.add_single_service_config("sns_tags", [])
    fake_sns_client = as_client(FakeSNSClient(n_std_topics, n_fifo_topics, n_subs))
    fake_tagging_client = as_client(FakeTaggingClient())
    # TODO: FakeSNSClient shoud actually subclass SNSClient.
    topics_fetcher = SNSTopicsFetcher(fake_sns_client, fake_tagging_client, "region", config)
    return SNSLimits(
        client=fake_sns_client,
        region="region",
        config=config,
        sns_topics_fetcher=topics_fetcher,
    )


@pytest.mark.parametrize(
    ["n_std_topics", "n_fifo_topics", "n_subs"],
    [pytest.param(0, 0, 0, id="no sns services"), pytest.param(3, 3, 3, id="some sns data")],
)
def test_agent_aws_sns_limits(n_std_topics: int, n_fifo_topics: int, n_subs: int) -> None:
    sns_limits = _create_sns_limits(n_std_topics, n_fifo_topics, n_subs)
    sns_limits_results = sns_limits.run().results

    assert sns_limits.cache_interval == 300
    assert sns_limits.period == 600
    assert sns_limits.name == "sns_limits"
    limits_topics_standard: AWSRegionLimit = sns_limits_results[0].content[0]
    limits_topics_fifo: AWSRegionLimit = sns_limits_results[0].content[1]
    assert limits_topics_standard.amount == n_std_topics
    assert limits_topics_fifo.amount == n_fifo_topics


def test_sns_limits_of_one_account_are_not_cached_for_another() -> None:
    _create_sns_limits(1, 0, 0, account_id="111111111111").run(use_cache=True)

    results = _create_sns_limits(2, 0, 0, account_id="222222222222").run(use_cache=True).results

    limits_topics_standard: AWSRegionLimit = results[0].content[0]
    assert limits_topics_standard.amount == 2


def test_sns_summary_does_not_list_topics_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("sns_names", None)
    config.add_service_tags("sns_tags", (None, None))
    client = FakeSNSClient(n_std_topics=0, n_fifo_topics=0, n_subs=0)
    fetcher = SNSTopicsFetcher(as_client(client), as_client(FakeTaggingClient()), "region", config)
    distributor = ResultDistributor()
    sns_limits = SNSLimits(as_client(client), "region", config, fetcher, distributor)
    sns_summary = SNSSummary(as_client(client), "region", config, fetcher, distributor)
    distributor.add(sns_limits.name, sns_summary)

    sns_limits.run()
    sns_summary.run()

    assert client.paginated_operations.count("list_topics") == 1


class CountingTaggingClient:
    def __init__(self) -> None:
        self.tag_listings = 0

    def get_paginator(self, operation_name: str) -> TaggingPaginator:
        assert operation_name == "get_resources"
        self.tag_listings += 1
        return TaggingPaginator()


def test_sns_summary_does_not_fetch_tags_without_topics() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("sns_names", None)
    config.add_service_tags("sns_tags", (None, None))
    client = as_client(FakeSNSClient(n_std_topics=0, n_fifo_topics=0, n_subs=0))
    tagging_client = CountingTaggingClient()
    fetcher = SNSTopicsFetcher(client, as_client(tagging_client), "region", config)
    sns_summary = SNSSummary(client, "region", config, fetcher)

    sns_summary.run()

    assert tagging_client.tag_listings == 0


SNSSectionsOut = tuple[SNSSummary, SNSSMS, SNS, SNSTopicCloudwatch]


class SNSSections(Protocol):
    def __call__(
        self,
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> SNSSectionsOut: ...


@pytest.fixture()
def get_sns_sections() -> SNSSections:
    def _create_sns_sections(
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> SNSSectionsOut:
        region = "eu-west-1"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("sns_names", names)
        config.add_service_tags("sns_tags", tags)

        distributor = ResultDistributor()

        fake_sns_client = as_client(FakeSNSClient(n_std_topics=3, n_fifo_topics=2, n_subs=7))
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())
        fake_tagging_client = as_client(FakeTaggingClient())

        # TODO: FakeSNSClient shoud actually subclass SNSClient, FakeCloudwatchClient should subclass CloudWatchClient, etc.
        sns_topics_fetcher = SNSTopicsFetcher(fake_sns_client, fake_tagging_client, region, config)
        sns_summary = SNSSummary(fake_sns_client, region, config, sns_topics_fetcher, distributor)
        sns_sms = SNSSMS(fake_cloudwatch_client, region, config)
        sns = SNS(fake_cloudwatch_client, region, config, distributor)
        sns_topic = SNSTopicCloudwatch(fake_cloudwatch_client, region, config)

        distributor.add(sns_summary.name, sns)
        distributor.add(sns.name, sns_topic)
        distributor.add(sns_summary.name, sns_topic)

        return sns_summary, sns_sms, sns, sns_topic

    return _create_sns_sections


sns_params = [
    (None, (None, None), ALL_TOPICS),
    (
        ["TopicName-1", "TopicName-4.fifo"],
        (None, None),
        ["TopicName-1 [eu-west-1]", "TopicName-4.fifo [eu-west-1]"],
    ),
    (None, (["test-tag-key-0"], ["test-tag-value-0"]), ["TopicName-3.fifo [eu-west-1]"]),
    (None, (["test-tag-key-0"], ["wrong-tag-value"]), []),
    (None, (["wrong-tag-key"], ["test-tag-value-0"]), []),
    (["NONEXISTINGID"], (None, None), []),
]


@pytest.mark.parametrize("names, tags, found_services_name", sns_params)
def test_agent_aws_sns(
    get_sns_sections: SNSSections,
    names: list[str] | None,
    tags: OverallTags,
    found_services_name: list[str],
) -> None:
    sns_summary, _sns_sms, sns, _sns_topic = get_sns_sections(names, tags)
    sns_summary_results = sns_summary.run().results

    assert sns.name == "sns_cloudwatch"
    perform_agent_aws_sns_cloudwatch_test(sns, found_services_name, 3)

    assert sns_summary.cache_interval == 300
    assert sns_summary.period == 600

    if found_services_name:
        assert len(sns_summary_results) == 1
        sns_summary_result = sns_summary_results[0]
        assert sns_summary_result.piggyback_hostname == ACCOUNT_HOST
        assert {e["ItemId"] for e in sns_summary_result.content} == set(found_services_name)
    else:
        assert len(sns_summary_results) == 0


# Cloudwatch doesn't provide SNS SMS data by SNS Topic so names and tags are ignored since they
# can't be applied
sns_sms_params = [
    (None, (None, None), ["eu-west-1"]),
    (
        ["TopicName-1", "TopicName-4.fifo"],
        (None, None),
        ["eu-west-1"],
    ),
    (None, (["test-tag-key-0"], ["test-tag-value-0"]), ["eu-west-1"]),
    (None, (["test-tag-key-0"], ["wrong-tag-value"]), ["eu-west-1"]),
    (None, (["wrong-tag-key"], ["test-tag-value-0"]), ["eu-west-1"]),
    (["NONEXISTINGID"], (None, None), ["eu-west-1"]),
]


@pytest.mark.parametrize("names, tags, found_services_name", sns_sms_params)
def test_agent_aws_sns_sms(
    get_sns_sections: SNSSections,
    names: list[str] | None,
    tags: OverallTags,
    found_services_name: list[str],
) -> None:
    _sns_summary, sns_sms, _sns, _sns_topic = get_sns_sections(names, tags)
    assert sns_sms.name == "sns_sms_cloudwatch"
    perform_agent_aws_sns_cloudwatch_test(sns_sms, found_services_name, 2)


def perform_agent_aws_sns_cloudwatch_test(
    sns_section: SNSSMS | SNS,
    found_services_name: list[str],
    metrics_per_topic: int,
) -> None:
    assert sns_section.cache_interval == 300
    assert sns_section.period == 600

    sns_results = sns_section.run().results

    if found_services_name:
        assert len(sns_results) == 1
        sns_result = sns_results[0]
        assert sns_result.piggyback_hostname == ACCOUNT_HOST
        assert {e["Label"] for e in sns_result.content} == set(found_services_name)
        assert len(sns_result.content) == metrics_per_topic * len(found_services_name)
    else:
        assert len(sns_results) == 0


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (
            TagsImportPatternOption.import_all,
            {
                "arn:aws:sns:eu-west-1:710145618630:TopicName-3.fifo": [
                    "test-tag-key-0",
                    "test-tag-key-1",
                ]
            },
        ),
        (r".*-1$", {"arn:aws:sns:eu-west-1:710145618630:TopicName-3.fifo": ["test-tag-key-1"]}),
        (
            TagsImportPatternOption.ignore_all,
            {},
        ),
    ],
)
def test_agent_aws_sns_summary_filters_tags(
    get_sns_sections: SNSSections,
    tag_import: TagsOption,
    expected_tags: dict[str, Sequence[str]],
) -> None:
    sns_summary, _sns_sms, _sns, _sns_topic = get_sns_sections(None, (None, None), tag_import)
    sns_summary_results = sns_summary.run().results
    sns_summary_result = sns_summary_results[0]

    for result in sns_summary_result.content:
        assert list(result["TagsForCmkLabels"].keys()) == expected_tags.get(result["ARN"], [])


def test_agent_aws_sns_puts_each_topic_on_its_own_host(get_sns_sections: SNSSections) -> None:
    sns_summary, _sns_sms, sns, sns_topic = get_sns_sections(None, (None, None))
    sns_summary.run()
    sns.run()

    sns_topic_results = sns_topic.run().results

    assert {
        result.piggyback_hostname: {row["Label"] for row in result.content}
        for result in sns_topic_results
    } == {host: {f"{topic} [eu-west-1]"} for topic, host in TOPIC_HOSTS.items()}


def test_agent_aws_sns_topic_hosts_get_the_resource_labels(get_sns_sections: SNSSections) -> None:
    sns_summary, _sns_sms, sns, sns_topic = get_sns_sections(None, (None, None))
    sns_summary.run()
    sns.run()

    sns_topic_results = sns_topic.run().results

    # Only the fourth topic has tags.
    tags = {
        "cmk/aws/tag/test-tag-key-0": "test-tag-value-0",
        "cmk/aws/tag/test-tag-key-1": "test-tag-value-1",
    }
    assert {
        result.piggyback_hostname: result.piggyback_host_labels for result in sns_topic_results
    } == {
        host: {
            "cmk/aws/service": "sns",
            "cmk/aws/name": topic,
            "cmk/aws/resource_id": topic,
            "cmk/aws/region": "eu-west-1",
            "cmk/aws/arn": f"arn:aws:sns:eu-west-1:710145618630:{topic}",
            **(tags if topic == "TopicName-3.fifo" else {}),
        }
        for topic, host in TOPIC_HOSTS.items()
    }


def test_agent_aws_sns_creates_no_topic_host_without_topics(get_sns_sections: SNSSections) -> None:
    sns_summary, _sns_sms, sns, sns_topic = get_sns_sections(["NONEXISTINGID"], (None, None))
    sns_summary.run()
    sns.run()

    assert not sns_topic.run().results
