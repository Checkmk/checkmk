#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Protocol, TypedDict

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
from cmk.plugins.aws_v2.special_agent.sections.dynamodb import (
    DynamoDB,
    DynamoDBLimits,
    DynamoDBSummary,
    DynamoDBTable,
)

from .agent_aws_fake_clients import (
    as_client,
    DynamoDBDescribeLimitsIB,
    DynamoDBDescribeTableIB,
    DynamoDBListTagsOfResourceIB,
    FakeCloudwatchClient,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
TABLE_HOSTS = {
    "TableName-0": TargetHost("aws_dynamodb_table_TableName-0_d7dffb80"),
    "TableName-1": TargetHost("aws_dynamodb_table_TableName-1_edd21086"),
    "TableName-2": TargetHost("aws_dynamodb_table_TableName-2_fcc99407"),
}


class PaginatorTables:
    def paginate(self) -> Iterator[Mapping[str, list[str]]]:
        yield {"TableNames": ["TableName-0", "TableName-1", "TableName-2"]}


class PaginatorTags:
    def paginate(self, ResourceArn: str | None = None) -> Iterator[Mapping[str, object]]:
        if ResourceArn == "TableArn-2":  # the third table has no tags
            tags = []
        else:
            tags = DynamoDBListTagsOfResourceIB.create_instances(amount=3)
        yield {"Tags": tags, "NextToken": "string"}


class ResourceNotFoundException(Exception):
    pass


class Exceptions:
    def __init__(self) -> None:
        self.ResourceNotFoundException = ResourceNotFoundException


class EmptyPaginatorTables:
    def paginate(self) -> Iterator[Mapping[str, list[str]]]:
        yield {"TableNames": []}


class FakeEmptyDynamoDBClient:
    def __init__(self) -> None:
        self.table_listings = 0

    def describe_limits(self) -> Mapping[str, object]:
        return DynamoDBDescribeLimitsIB.create_instances(amount=1)[0]

    def get_paginator(self, operation_name: str) -> EmptyPaginatorTables:
        assert operation_name == "list_tables"
        self.table_listings += 1
        return EmptyPaginatorTables()


def test_dynamodb_summary_does_not_list_tables_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("dynamodb_names", None)
    config.add_service_tags("dynamodb_tags", (None, None))
    client = FakeEmptyDynamoDBClient()
    distributor = ResultDistributor()
    dynamodb_limits = DynamoDBLimits(as_client(client), "region", config, distributor)
    dynamodb_summary = DynamoDBSummary(as_client(client), "region", config, distributor)
    distributor.add(dynamodb_limits.name, dynamodb_summary)

    dynamodb_limits.run()
    dynamodb_summary.run()

    assert client.table_listings == 1


class FakeDynamoDBClient:
    def __init__(self) -> None:
        self._tables = DynamoDBDescribeTableIB.create_instances(amount=3)
        self.exceptions = Exceptions()

    def describe_limits(self) -> Mapping[str, object]:
        return DynamoDBDescribeLimitsIB.create_instances(amount=1)[0]

    def describe_table(self, TableName: str | None = None) -> Mapping[str, object]:
        if TableName not in ["TableName-0", "TableName-1", "TableName-2"]:
            raise self.exceptions.ResourceNotFoundException
        idx = int(TableName[-1])
        return {"Table": self._tables[idx]}

    def get_paginator(self, operation_name: str) -> PaginatorTables | PaginatorTags:
        if operation_name == "list_tables":
            return PaginatorTables()
        if operation_name == "list_tags_of_resource":
            return PaginatorTags()
        raise NotImplementedError

    def list_tags_of_resource(self, ResourceArn: str | None = None) -> Mapping[str, object]:
        if ResourceArn == "TableArn-2":  # the third table has no tags
            tags = []
        else:
            tags = DynamoDBListTagsOfResourceIB.create_instances(amount=3)
        return {"Tags": tags, "NextToken": "string"}


DynamoDBSection = DynamoDBLimits | DynamoDBSummary | DynamoDBTable | DynamoDB
DynamobSectionsOut = dict[str, DynamoDBSection]


class DynamobSections(Protocol):
    def __call__(
        self,
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> DynamobSectionsOut: ...


@pytest.fixture()
def get_dynamodb_sections() -> DynamobSections:
    def _create_dynamodb_sections(
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> DynamobSectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("dynamodb_names", names)
        config.add_service_tags("dynamodb_tags", tags)

        fake_dynamodb_client = as_client(FakeDynamoDBClient())
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeDynamoDBClient shoud actually subclass DynamoDBClient, etc.
        dynamodb_limits = DynamoDBLimits(fake_dynamodb_client, region, config, distributor)
        dynamodb_summary = DynamoDBSummary(fake_dynamodb_client, region, config, distributor)
        dynamodb_table = DynamoDBTable(fake_cloudwatch_client, region, config)
        dynamodb = DynamoDB(fake_dynamodb_client, region, config)

        distributor.add(dynamodb_limits.name, dynamodb_summary)
        distributor.add(dynamodb_summary.name, dynamodb_table)
        distributor.add(dynamodb_summary.name, dynamodb)

        return {
            "dynamodb_limits": dynamodb_limits,
            "dynamodb_summary": dynamodb_summary,
            "dynamodb_table": dynamodb_table,
            "dynamodb": dynamodb,
        }

    return _create_dynamodb_sections


dynamodb_params = [
    (
        None,
        (None, None),
        ["TableName-0", "TableName-1", "TableName-2"],
    ),
    (
        None,
        (["FOO"], ["BAR"]),
        [],
    ),
    (
        None,
        (["Key-0"], ["Value-0"]),
        ["TableName-0", "TableName-1"],
    ),
    (
        None,
        (["Key-0", "Key-0"], ["Value-0", "Bar"]),
        ["TableName-0", "TableName-1"],
    ),
    (
        ["TableName-0"],
        (None, None),
        ["TableName-0"],
    ),
    (
        ["TableName-0", "Foobar"],
        (None, None),
        ["TableName-0"],
    ),
    (
        ["TableName-0", "TableName-1"],
        (None, None),
        ["TableName-0", "TableName-1"],
    ),
    (
        ["TableName-0", "TableName-2"],
        (["FOO"], ["BAR"]),
        ["TableName-0", "TableName-2"],
    ),
]


class _ProvisionedTableInfo(TypedDict):
    TableName: str
    ProvisionedThroughput: Mapping[str, int]


def _get_provisioned_table_names(tables: Iterable[_ProvisionedTableInfo]) -> list[str]:
    return [
        table["TableName"]
        for table in tables
        if (table["ProvisionedThroughput"]["ReadCapacityUnits"] != 0)
        | (table["ProvisionedThroughput"]["WriteCapacityUnits"] != 0)
    ]


@pytest.mark.parametrize("names,tags,found_instances", dynamodb_params)
def test_agent_aws_dynamodb_limits(
    get_dynamodb_sections: DynamobSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],  # noqa: ARG001
) -> None:
    dynamodb_sections = get_dynamodb_sections(names, tags)
    dynamodb_limits = dynamodb_sections["dynamodb_limits"]
    dynamodb_summary = dynamodb_sections["dynamodb_summary"]
    dynamodb_limits_results = dynamodb_limits.run().results
    dynamodb_limits_content = dynamodb_summary._get_colleague_contents().content  # noqa: SLF001

    assert dynamodb_limits.cache_interval == 300
    assert dynamodb_limits.period == 600
    assert dynamodb_limits.name == "dynamodb_limits"

    provisioned_table_names = _get_provisioned_table_names(dynamodb_limits_content)
    for result in dynamodb_limits_results:
        if result.piggyback_hostname == ACCOUNT_HOST:
            assert len(result.content) == 3  # additionally number of tables
        else:
            assert len(result.content) == 2
            assert result.piggyback_hostname in {
                TABLE_HOSTS[name] for name in provisioned_table_names
            }


def _test_summary(
    dynamodb_summary: DynamoDBSection,
    found_instances: Sequence[str],
) -> None:
    dynamodb_summary_results = dynamodb_summary.run().results

    assert dynamodb_summary.cache_interval == 300
    assert dynamodb_summary.period == 600
    assert dynamodb_summary.name == "dynamodb_summary"

    if found_instances:
        assert len(dynamodb_summary_results) == 1
        dynamodb_summary_results = dynamodb_summary_results[0]
        assert dynamodb_summary_results.piggyback_hostname == ACCOUNT_HOST
        assert len(dynamodb_summary_results.content) == len(found_instances)

    else:
        assert len(dynamodb_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", dynamodb_params)
def test_agent_aws_dynamodb_summary_w_limits(
    get_dynamodb_sections: DynamobSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    dynamodb_sections = get_dynamodb_sections(names, tags)
    _dynamodb_limits_results = dynamodb_sections["dynamodb_limits"].run().results
    _test_summary(dynamodb_sections["dynamodb_summary"], found_instances)


@pytest.mark.parametrize("names,tags,found_instances", dynamodb_params)
def test_agent_aws_dynamodb_summary_wo_limits(
    get_dynamodb_sections: DynamobSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    dynamodb_sections = get_dynamodb_sections(names, tags)
    _test_summary(dynamodb_sections["dynamodb_summary"], found_instances)


def _test_table(
    dynamodb_table: DynamoDBSection,
    found_instances: Sequence[str],
) -> None:
    dynamodb_table_results = dynamodb_table.run().results

    assert dynamodb_table.cache_interval == 300
    assert dynamodb_table.period == 600
    assert dynamodb_table.name == "dynamodb_table"
    assert len(dynamodb_table_results) == len(found_instances)
    for result in dynamodb_table_results:
        assert result.piggyback_hostname != ACCOUNT_HOST
        assert len(result.content) == 13  # 12 metrics + provisioned throughput


@pytest.mark.parametrize("names,tags,found_instances", dynamodb_params)
def test_agent_aws_dynamodb_tables_w_limits(
    get_dynamodb_sections: DynamobSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    dynamodb_sections = get_dynamodb_sections(names, tags)
    _dynamodb_limits_results = dynamodb_sections["dynamodb_limits"].run().results
    _dynamodb_summary_results = dynamodb_sections["dynamodb_summary"].run().results
    _test_table(dynamodb_sections["dynamodb_table"], found_instances)


@pytest.mark.parametrize("names,tags,found_instances", dynamodb_params)
def test_agent_aws_dynamodb_tables_wo_limits(
    get_dynamodb_sections: DynamobSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    dynamodb_sections = get_dynamodb_sections(names, tags)
    _dynamodb_summary_results = dynamodb_sections["dynamodb_summary"].run().results
    _test_table(dynamodb_sections["dynamodb_table"], found_instances)


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (
            TagsImportPatternOption.import_all,
            {
                "TableName-0": ["Key-0", "Key-1", "Key-2"],
                "TableName-1": ["Key-0", "Key-1", "Key-2"],
                "TableName-2": [],
            },
        ),
        (r".*-1$", {"TableName-0": ["Key-1"], "TableName-1": ["Key-1"], "TableName-2": []}),
        (
            TagsImportPatternOption.ignore_all,
            {"TableName-0": [], "TableName-1": [], "TableName-2": []},
        ),
    ],
)
def test_agent_aws_dynamodb_summary_filters_tags(
    get_dynamodb_sections: DynamobSections,
    tag_import: TagsOption,
    expected_tags: dict[str, Sequence[str]],
) -> None:
    dynamodb_sections = get_dynamodb_sections(None, (None, None), tag_import)
    dynamodb_summary_results = dynamodb_sections["dynamodb_summary"].run().results
    dynamodb_summary_result = dynamodb_summary_results[0]

    for result in dynamodb_summary_result.content:
        assert list(result["TagsForCmkLabels"].keys()) == expected_tags[result["TableName"]]


def test_agent_aws_dynamodb_table_metrics_go_to_a_host_per_table(
    get_dynamodb_sections: DynamobSections,
) -> None:
    dynamodb_sections = get_dynamodb_sections(None, (None, None))
    dynamodb_sections["dynamodb_summary"].run()

    dynamodb_table_results = dynamodb_sections["dynamodb_table"].run().results

    assert sorted(result.piggyback_hostname for result in dynamodb_table_results) == sorted(
        TABLE_HOSTS.values()
    )


def test_agent_aws_dynamodb_table_hosts_get_the_resource_labels(
    get_dynamodb_sections: DynamobSections,
) -> None:
    dynamodb_sections = get_dynamodb_sections(None, (None, None))
    dynamodb_sections["dynamodb_summary"].run()

    results = dynamodb_sections["dynamodb"].run().results

    # The third table has no tags.
    tags = {
        "cmk/aws/tag/Key-0": "Value-0",
        "cmk/aws/tag/Key-1": "Value-1",
        "cmk/aws/tag/Key-2": "Value-2",
    }
    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results} == {
        TABLE_HOSTS[f"TableName-{i}"]: {
            "cmk/aws/service": "dynamodb",
            "cmk/aws/name": f"TableName-{i}",
            "cmk/aws/resource_id": f"TableId-{i}",
            "cmk/aws/region": "region",
            "cmk/aws/arn": f"TableArn-{i}",
            **(tags if i < 2 else {}),
        }
        for i in range(3)
    }
