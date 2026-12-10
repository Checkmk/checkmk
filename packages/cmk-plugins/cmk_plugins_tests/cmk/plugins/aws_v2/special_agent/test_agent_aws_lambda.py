#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

from argparse import Namespace as Args
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, override, Unpack

import pytest
from mypy_boto3_logs.client import CloudWatchLogsClient
from mypy_boto3_logs.type_defs import GetQueryResultsRequestTypeDef, GetQueryResultsResponseTypeDef

from cmk.plugins.aws_v2.special_agent.config import (
    AWSConfig,
    NamingConvention,
    NonEC2PiggybackTemplate,
    OverallTags,
    TagsImportPatternOption,
    TagsOption,
)
from cmk.plugins.aws_v2.special_agent.hosts import TargetHost
from cmk.plugins.aws_v2.special_agent.runner import _create_lamdba_sections
from cmk.plugins.aws_v2.special_agent.sections.aws_lambda import (
    LambdaCloudwatch,
    LambdaCloudwatchInsights,
    LambdaProvisionedConcurrency,
    LambdaRegionLimits,
    LambdaSummary,
)
from cmk.plugins.aws_v2.special_agent.sections.core import ResultDistributor

from .agent_aws_fake_clients import (
    as_client,
    Entity,
    FakeCloudwatchClient,
    FakeCloudwatchClientLogsClient,
    LambdaListFunctionsIB,
    LambdaListProvisionedConcurrencyConfigsIB,
    LambdaListTagsInstancesIB,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
FUNCTION_HOSTS = {
    "FunctionName-0": TargetHost("aws_lambda_function_FunctionName-0_c6f31aff"),
    "FunctionName-1": TargetHost("aws_lambda_function_FunctionName-1_29a018f2"),
}


class PaginatorListFunctions:
    def paginate(self) -> Iterator[Mapping[str, Any]]:
        yield {"Functions": LambdaListFunctionsIB.create_instances(2)}


class PaginatorProvisionedConcurrencyConfigs:
    def paginate(self, FunctionName: str) -> Iterator[Mapping[str, Any]]:
        configs = LambdaListProvisionedConcurrencyConfigsIB.create_instances(2)
        # The ARN of an alias starts with the ARN of its function.
        for idx, config in enumerate(configs):
            config["FunctionArn"] = (
                f"arn:aws:lambda:eu-central-1:123456789:function:{FunctionName}:Alias-{idx}"
            )
        yield {"ProvisionedConcurrencyConfigs": configs}


class FakeLambdaClient:
    def get_paginator(self, operation_name: str) -> Any:
        if operation_name == "list_functions":
            return PaginatorListFunctions()
        if operation_name == "list_provisioned_concurrency_configs":
            return PaginatorProvisionedConcurrencyConfigs()
        return None

    def list_tags(self, Resource: str) -> Mapping[str, Mapping[Entity, Entity]]:
        tags: Mapping[Entity, Entity] = {}
        if Resource == "arn:aws:lambda:eu-central-1:123456789:function:FunctionName-0":
            tags = LambdaListTagsInstancesIB.create_instances(amount=3)
        return {"Tags": tags}

    def get_account_settings(self) -> Mapping[str, Any]:
        return {
            "AccountLimit": {
                "TotalCodeSize": 123,
                "CodeSizeUnzipped": 123,
                "CodeSizeZipped": 123,
                "ConcurrentExecutions": 123,
                "UnreservedConcurrentExecutions": 123,
            },
            "AccountUsage": {"TotalCodeSize": 123, "FunctionCount": 123},
        }


class TagRecordingLambdaClient(FakeLambdaClient):
    def __init__(self) -> None:
        self.tagged_resources: list[str] = []

    @override
    def list_tags(self, Resource: str) -> Mapping[str, Mapping[Entity, Entity]]:
        self.tagged_resources.append(Resource)
        return super().list_tags(Resource)


def create_config(
    names: Sequence[str] | None, tags: OverallTags, tag_import: TagsOption
) -> AWSConfig:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
        tag_import,
    ).for_account("123456789012")
    config.add_single_service_config("lambda_names", names)
    config.add_service_tags("lambda_tags", tags)
    return config


def get_lambda_sections(
    names: Sequence[str] | None,
    tags: OverallTags,
    tag_import: TagsOption = TagsImportPatternOption.import_all,
) -> tuple[
    LambdaRegionLimits,
    LambdaSummary,
    LambdaProvisionedConcurrency,
    LambdaCloudwatch,
    LambdaCloudwatchInsights,
]:
    distributor = ResultDistributor()

    # TODO: FakeLambdaClient shoud actually subclass LambdaClient, etc.
    return _create_lamdba_sections(
        as_client(FakeLambdaClient()),
        as_client(FakeCloudwatchClient()),
        as_client(FakeCloudwatchClientLogsClient()),
        "region",
        create_config(names, tags, tag_import),
        distributor,
    )


def test_lambda_summary_fetches_tags_only_of_the_named_functions() -> None:
    client = TagRecordingLambdaClient()
    config = create_config(["FunctionName-0"], (None, None), TagsImportPatternOption.import_all)
    lambda_summary = LambdaSummary(as_client(client), "region", config)

    lambda_summary.run()

    assert client.tagged_resources == [
        "arn:aws:lambda:eu-central-1:123456789:function:FunctionName-0"
    ]


no_tags_or_names_params = [
    (None, (None, None)),
]

summary_params = [
    (
        None,
        (None, None),
        [
            "FunctionName-0",
            "FunctionName-1",
        ],
    ),
    (
        ["FunctionName-0"],
        (None, None),
        [
            "FunctionName-0",
        ],
    ),
    (
        None,
        (["Tag-0"], ["Value-0"]),
        [
            "FunctionName-0",
        ],
    ),
]


@pytest.mark.parametrize("names,tags", no_tags_or_names_params)
def test_agent_aws_lambda_region_limits(
    names: Sequence[str],
    tags: OverallTags,
) -> None:
    (
        lambda_limits,
        _lambda_summary,
        _lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(names, tags)
    lambda_limits_results = lambda_limits.run()
    assert lambda_limits.cache_interval == 300
    assert lambda_limits.period == 600
    assert lambda_limits.name == "lambda_region_limits"
    assert len(lambda_limits_results[0][0].content) == 3


@pytest.mark.parametrize("names,tags,expected", summary_params)
def test_agent_aws_lambda_summary(
    names: Sequence[str], tags: OverallTags, expected: Sequence[str]
) -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(names, tags)
    lambda_provisioned_concurrency_configuration.run()
    lambda_summary_results = lambda_summary.run().results

    assert lambda_summary.cache_interval == 300
    assert lambda_summary.period == 600
    assert lambda_summary.name == "lambda_summary"
    assert {
        result.piggyback_hostname: [
            lambda_function["FunctionName"] for lambda_function in result.content
        ]
        for result in lambda_summary_results
    } == {FUNCTION_HOSTS[function_name]: [function_name] for function_name in expected}


@pytest.mark.parametrize("names,tags", no_tags_or_names_params)
def test_agent_aws_lambda_cloudwatch(names: Sequence[str], tags: OverallTags) -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(
        names,
        tags,
    )
    lambda_summary.run()
    lambda_provisioned_concurrency_configuration.run()
    # We are asserting that the colleague contents is present because otherwise the test is not
    # checking anything
    assert lambda_cloudwatch._get_colleague_contents().content  # noqa: SLF001
    _lambda_cloudwatch_results = lambda_cloudwatch.run().results

    assert lambda_cloudwatch.cache_interval == 300
    assert lambda_cloudwatch.period == 600
    assert lambda_cloudwatch.name == "lambda"
    assert sum(len(result.content) for result in _lambda_cloudwatch_results) == 84  # all metrics


@pytest.mark.parametrize("names,tags", no_tags_or_names_params)
def test_agent_aws_lambda_provisioned_concurrency_configuration(
    names: Sequence[str], tags: OverallTags
) -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(
        names,
        tags,
    )
    lambda_summary.run()
    # We are asserting that the colleague contents is present because otherwise the test is not
    # checking anything
    assert lambda_provisioned_concurrency_configuration._get_colleague_contents().content  # noqa: SLF001
    lambda_provisioned_concurrency_configuration_results = (
        lambda_provisioned_concurrency_configuration.run().results
    )

    for result in lambda_provisioned_concurrency_configuration_results:
        for _, provisioned_concurrency_config in result.content.items():
            for alias in provisioned_concurrency_config:
                assert alias["FunctionArn"].find("Alias") != -1


@pytest.mark.parametrize("names,tags", no_tags_or_names_params)
def test_agent_aws_lambda_cloudwatch_insights(names: Sequence[str], tags: OverallTags) -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        lambda_cloudwatch_insights,
    ) = get_lambda_sections(
        names,
        tags,
    )
    lambda_summary.run()
    lambda_provisioned_concurrency_configuration.run()
    # We are asserting that the colleague contents is present because otherwise the test is not
    # checking anything
    assert lambda_cloudwatch_insights._get_colleague_contents().content  # noqa: SLF001
    lambda_cloudwatch_logs_results = lambda_cloudwatch_insights.run().results

    assert lambda_cloudwatch_insights.cache_interval == 300
    assert lambda_cloudwatch_insights.period == 600
    assert lambda_cloudwatch_insights.name == "lambda_cloudwatch_insights"

    # We should have at least a result otherwise the test is not checking anything
    assert lambda_cloudwatch_logs_results[0].content
    for result in lambda_cloudwatch_logs_results:
        for function_arn, metrics in result.content.items():
            function_name = function_arn.split(":")[-1]
            assert (
                function_name
                not in {
                    "FunctionName-1",  # In the simulation data, the FunctionName-1 log group doesn't exist so we shouldn't have metrics for it
                    "deleted-function",  # In the simulation data, deleted-function is a non-existing function with an existing log group
                }
            )
            assert len(metrics) == 4  # all metrics


def test_lambda_cloudwatch_insights_query_results_timeout() -> None:
    class CloudWatchLogsClientStub(CloudWatchLogsClient):
        def __init__(self) -> None:
            pass

        @override
        def get_query_results(
            self, **kwargs: Unpack[GetQueryResultsRequestTypeDef]
        ) -> GetQueryResultsResponseTypeDef:
            return {
                "queryLanguage": "CWLI",
                "results": [[]],
                "statistics": {
                    "recordsMatched": 2.0,
                    "recordsScanned": 6.0,
                    "bytesScanned": 710.0,
                },
                "status": "Running",
                "encryptionKey": "I made this up to make mypy happy",
                "ResponseMetadata": {
                    "RequestId": "0bb17f7e-1230-474a-a9dc-93d583a6a01a",
                    "HostId": "I made this up to make mypy happy",
                    "HTTPStatusCode": 200,
                    "HTTPHeaders": {},
                    "RetryAttempts": 0,
                },
            }

    client = CloudWatchLogsClientStub()
    result = LambdaCloudwatchInsights.query_results(
        client=client,
        query_id="FakeQueryId",
        timeout_seconds=0.001,
        sleep_duration=0.001,
    )
    assert result is None


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (TagsImportPatternOption.import_all, ["Tag-0", "Tag-1", "Tag-2"]),
        (r".*-1$", ["Tag-1"]),
        (TagsImportPatternOption.ignore_all, []),
    ],
)
def test_agent_aws_lambda_tags_are_filtered(
    tag_import: TagsOption,
    expected_tags: list[str],
) -> None:
    (
        _lambda_limits,
        lambda_summary,
        _lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(None, (None, None), tag_import)
    results = lambda_summary.run().results

    # We assume all functions follow the same schema so we don't repeat the test n times
    row = results[0].content[0]
    assert list(row["TagsForCmkLabels"].keys()) == expected_tags


def test_agent_aws_lambda_puts_each_function_on_its_own_host() -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        lambda_cloudwatch_insights,
    ) = get_lambda_sections(None, (None, None))
    lambda_summary.run()

    results = {
        section.name: {
            result.piggyback_hostname: list(result.content) for result in section.run().results
        }
        for section in (lambda_provisioned_concurrency_configuration, lambda_cloudwatch_insights)
    }

    function_arn = "arn:aws:lambda:eu-central-1:123456789:function:FunctionName"
    assert results == {
        "lambda_provisioned_concurrency": {
            FUNCTION_HOSTS["FunctionName-0"]: [f"{function_arn}-0"],
            FUNCTION_HOSTS["FunctionName-1"]: [f"{function_arn}-1"],
        },
        # In the simulation data, only FunctionName-0 has a log group.
        "lambda_cloudwatch_insights": {FUNCTION_HOSTS["FunctionName-0"]: [f"{function_arn}-0"]},
    }


def test_agent_aws_lambda_puts_the_aliases_on_the_host_of_their_function() -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(None, (None, None))
    lambda_summary.run()
    lambda_provisioned_concurrency_configuration.run()

    results = lambda_cloudwatch.run().results

    function_arn = "arn:aws:lambda:eu-central-1:123456789:function:FunctionName"
    assert {
        result.piggyback_hostname: {row["Label"] for row in result.content} for result in results
    } == {
        FUNCTION_HOSTS[f"FunctionName-{i}"]: {
            f"{function_arn}-{i}",
            f"{function_arn}-{i}:Alias-0",
            f"{function_arn}-{i}:Alias-1",
        }
        for i in range(2)
    }


def test_agent_aws_lambda_region_limits_go_to_the_account_and_each_function_host() -> None:
    (
        lambda_limits,
        lambda_summary,
        _lambda_provisioned_concurrency_configuration,
        _lambda_cloudwatch,
        _lambda_cloudwatch_insights,
    ) = get_lambda_sections(None, (None, None))
    lambda_summary.run()

    results = lambda_limits.run().results

    assert {
        result.piggyback_hostname: [limit.key for limit in result.content] for result in results
    } == {
        host: ["total_code_size", "concurrent_executions", "unreserved_concurrent_executions"]
        for host in (ACCOUNT_HOST, *FUNCTION_HOSTS.values())
    }


def test_agent_aws_lambda_summary_gives_the_function_hosts_the_resource_labels() -> None:
    _lambda_limits, lambda_summary, *_ = get_lambda_sections(None, (None, None))

    results = lambda_summary.run().results

    # Only the first function has tags.
    function_arn = "arn:aws:lambda:eu-central-1:123456789:function:FunctionName"
    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results} == {
        FUNCTION_HOSTS["FunctionName-0"]: {
            "cmk/aws/service": "lambda",
            "cmk/aws/name": "FunctionName-0",
            "cmk/aws/resource_id": "FunctionName-0",
            "cmk/aws/region": "region",
            "cmk/aws/arn": f"{function_arn}-0",
            "cmk/aws/tag/Tag-0": "Value-0",
            "cmk/aws/tag/Tag-1": "Value-1",
            "cmk/aws/tag/Tag-2": "Value-2",
        },
        FUNCTION_HOSTS["FunctionName-1"]: {
            "cmk/aws/service": "lambda",
            "cmk/aws/name": "FunctionName-1",
            "cmk/aws/resource_id": "FunctionName-1",
            "cmk/aws/region": "region",
            "cmk/aws/arn": f"{function_arn}-1",
        },
    }


def test_agent_aws_lambda_function_hosts_get_the_function_arn() -> None:
    (
        _lambda_limits,
        lambda_summary,
        lambda_provisioned_concurrency_configuration,
        lambda_cloudwatch,
        lambda_cloudwatch_insights,
    ) = get_lambda_sections(None, (None, None))
    lambda_summary.run()

    results = [
        *lambda_provisioned_concurrency_configuration.run().results,
        *lambda_cloudwatch.run().results,
        *lambda_cloudwatch_insights.run().results,
    ]

    # The CloudWatch rows of an alias still give the host the ARN of its function.
    function_arn = "arn:aws:lambda:eu-central-1:123456789:function:FunctionName"
    assert results
    expected_labels = {
        FUNCTION_HOSTS[f"FunctionName-{i}"]: {
            "cmk/aws/service": "lambda",
            "cmk/aws/arn": f"{function_arn}-{i}",
        }
        for i in range(2)
    }
    assert all(
        result.piggyback_host_labels == expected_labels[TargetHost(result.piggyback_hostname)]
        for result in results
    )


class UnitRecordingCloudwatchClient(FakeCloudwatchClient):
    def __init__(self) -> None:
        self.units: dict[str, str] = {}

    @override
    def get_metric_data(
        self,
        MetricDataQueries: Iterable[Mapping[str, Any]],
        StartTime: str = "START",
        EndTime: str = "END",
    ) -> Mapping[str, Any]:
        queries = list(MetricDataQueries)
        for query in queries:
            self.units[query["MetricStat"]["Metric"]["MetricName"]] = query["MetricStat"]["Unit"]
        return super().get_metric_data(queries, StartTime, EndTime)


class ReversingCloudwatchClient(FakeCloudwatchClient):
    """Answers the queries in reverse order and can leave out the result of one metric.

    CloudWatch does not keep the order of the queries in its answer.
    """

    def __init__(self, left_out_metric: str | None) -> None:
        self._left_out_metric = left_out_metric

    @override
    def get_metric_data(
        self,
        MetricDataQueries: Iterable[Mapping[str, object]],
        StartTime: str = "START",
        EndTime: str = "END",
    ) -> Mapping[str, object]:
        response = super().get_metric_data(MetricDataQueries, StartTime, EndTime)
        results = [
            result
            for result in reversed(response["MetricDataResults"])
            if not result["Id"].endswith(f"_{self._left_out_metric}")
        ]
        return {**response, "MetricDataResults": results}


_LAMBDA_SUM_METRICS = {
    "DeadLetterErrors",
    "DestinationDeliveryFailures",
    "Errors",
    "Invocations",
    "ProvisionedConcurrencyInvocations",
    "ProvisionedConcurrencySpilloverInvocations",
    "ProvisionedConcurrentExecutions",
    "Throttles",
}


@pytest.mark.parametrize(
    "left_out_metric",
    [
        pytest.param(None, id="results in reverse order -> each metric gets its own period"),
        pytest.param(
            "ConcurrentExecutions",
            id="result of first metric left out -> each other metric gets its own period",
        ),
    ],
)
def test_agent_aws_lambda_adds_the_period_only_to_sum_metrics(
    left_out_metric: str | None,
) -> None:
    _limits, summary, provisioned_concurrency, lambda_cloudwatch, _insights = (
        _create_lamdba_sections(
            as_client(FakeLambdaClient()),
            as_client(ReversingCloudwatchClient(left_out_metric)),
            as_client(FakeCloudwatchClientLogsClient()),
            "region",
            create_config(None, (None, None), TagsImportPatternOption.import_all),
            ResultDistributor(),
        )
    )
    summary.run()
    provisioned_concurrency.run()

    rows = [row for result in lambda_cloudwatch.run().results for row in result.content]

    assert rows
    for row in rows:
        metric_name = row["Id"].split("_", 2)[2]
        period = lambda_cloudwatch.period if metric_name in _LAMBDA_SUM_METRICS else None
        assert row["Values"] == [(123.0, period)], f"{metric_name} must get the period {period}"


def test_agent_aws_lambda_asks_for_the_durations_in_milliseconds() -> None:
    # CloudWatch filters by the unit: with another unit it returns no values.
    cloudwatch = UnitRecordingCloudwatchClient()
    _limits, summary, provisioned_concurrency, lambda_cloudwatch, _insights = (
        _create_lamdba_sections(
            as_client(FakeLambdaClient()),
            as_client(cloudwatch),
            as_client(FakeCloudwatchClientLogsClient()),
            "region",
            create_config(None, (None, None), TagsImportPatternOption.import_all),
            ResultDistributor(),
        )
    )
    summary.run()
    provisioned_concurrency.run()

    lambda_cloudwatch.run()

    durations = ("Duration", "IteratorAge", "PostRuntimeExtensionsDuration")
    assert {name: cloudwatch.units[name] for name in durations} == dict.fromkeys(
        durations, "Milliseconds"
    )
