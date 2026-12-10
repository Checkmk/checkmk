#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Iterator, Mapping, Sequence
from typing import override, Protocol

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
from cmk.plugins.aws_v2.special_agent.sections.rds import (
    ON_INSTANCE_HOST,
    RDS,
    RDSLimits,
    RDSSummary,
)

from .agent_aws_fake_clients import (
    as_client,
    FakeCloudwatchClient,
    RDSDescribeAccountAttributesIB,
    RDSDescribeDBInstancesIB,
    RDSListTagsForResourceIB,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
INSTANCE_HOSTS = {
    "DBInstanceIdentifier-0": TargetHost("aws_rds_db_DBInstanceIdentifier-0_1f86a1a0"),
    "DBInstanceIdentifier-1": TargetHost("aws_rds_db_DBInstanceIdentifier-1_abeabb8f"),
    "DBInstanceIdentifier-2": TargetHost("aws_rds_db_DBInstanceIdentifier-2_0ea60392"),
}


class DBInstanceNotFoundFault(Exception):
    pass


class Exceptions:
    def __init__(self) -> None:
        self.DBInstanceNotFoundFault = DBInstanceNotFoundFault


class Paginator:
    def paginate(self, DBInstanceIdentifier: str | None = None) -> Iterator[Mapping[str, object]]:
        db_instances = RDSDescribeDBInstancesIB.create_instances(amount=3)
        if DBInstanceIdentifier is not None:
            db_instances = [
                instance
                for instance in db_instances
                if instance["DBInstanceIdentifier"] == DBInstanceIdentifier
            ]
        yield {
            "Marker": "string",
            "DBInstances": db_instances,
        }


class FakeRDSClient:
    def __init__(self) -> None:
        self.exceptions = Exceptions()

    def describe_account_attributes(self) -> Mapping[str, object]:
        return {
            "AccountQuotas": RDSDescribeAccountAttributesIB.create_instances(amount=1)[0][
                "AccountQuotas"
            ],
        }

    def list_tags_for_resource(self, ResourceName: str | None = None) -> Mapping[str, object]:
        if ResourceName == "DBInstanceArn-2":  # the third table has no tags
            tags = []
        else:
            tags = RDSListTagsForResourceIB.create_instances(amount=3)
        return {"TagList": tags}

    def get_paginator(self, operation_name: str) -> Paginator:
        if operation_name == "describe_db_instances":
            return Paginator()
        raise NotImplementedError


class TaggedInstancesPaginator(Paginator):
    @override
    def paginate(self, DBInstanceIdentifier: str | None = None) -> Iterator[Mapping[str, object]]:
        assert DBInstanceIdentifier is None
        instances = RDSDescribeDBInstancesIB.create_instances(amount=2)
        for instance in instances:
            instance["TagList"] = [{"Key": "name", "Value": instance["DBInstanceIdentifier"]}]
        yield {"DBInstances": instances}


class FakeTaggedRDSClient(FakeRDSClient):
    def __init__(self) -> None:
        super().__init__()
        self.tag_requests = 0

    @override
    def list_tags_for_resource(self, ResourceName: str | None = None) -> Mapping[str, object]:
        self.tag_requests += 1
        return super().list_tags_for_resource(ResourceName)

    @override
    def get_paginator(self, operation_name: str) -> Paginator:
        assert operation_name == "describe_db_instances"
        return TaggedInstancesPaginator()


def test_rds_summary_uses_the_tags_of_the_instance_description() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("rds_names", None)
    config.add_service_tags("rds_tags", (None, None))
    client = FakeTaggedRDSClient()
    rds_summary = RDSSummary(as_client(client), "region", config)

    instances = rds_summary.run().results[0].content

    assert client.tag_requests == 0
    assert [instance["TagsForCmkLabels"] for instance in instances] == [
        {"name": instance["DBInstanceIdentifier"]} for instance in instances
    ]


RDSSectionsOut = tuple[RDSLimits, RDSSummary, RDS]


class RDSSections(Protocol):
    def __call__(
        self,
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> RDSSectionsOut: ...


@pytest.fixture()
def get_rds_sections() -> RDSSections:
    def _create_rds_sections(
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> RDSSectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("rds_names", names)
        config.add_service_tags("rds_tags", tags)

        fake_rds_client = as_client(FakeRDSClient())
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeRDSClient shoud actually subclass RDSClient, etc.
        rds_limits = RDSLimits(as_client(FakeRDSClient()), region, config)
        rds_summary = RDSSummary(fake_rds_client, region, config, distributor)
        rds = RDS(fake_cloudwatch_client, region, config)
        distributor.add(rds_summary.name, rds)
        return rds_limits, rds_summary, rds

    return _create_rds_sections


rds_params = [
    (
        None,
        (None, None),
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-1", "DBInstanceIdentifier-2"],
    ),
    (
        None,
        (["FOO"], ["BAR"]),
        [],
    ),
    (
        None,
        (["Key-0"], ["Value-0"]),
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-1"],
    ),
    (
        None,
        (["Key-0", "Key-0"], ["Value-0", "Bar"]),
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-1"],
    ),
    (
        ["DBInstanceIdentifier-0"],
        (None, None),
        ["DBInstanceIdentifier-0"],
    ),
    (
        ["DBInstanceIdentifier-0", "Foobar"],
        (None, None),
        ["DBInstanceIdentifier-0"],
    ),
    (
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-1"],
        (None, None),
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-1"],
    ),
    (
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-2"],
        (["FOO"], ["BAR"]),
        ["DBInstanceIdentifier-0", "DBInstanceIdentifier-2"],
    ),
]


@pytest.mark.parametrize("names,tags,found_instances", rds_params)
def test_agent_aws_rds_limits(
    get_rds_sections: RDSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],  # noqa: ARG001
) -> None:
    rds_limits, _rds_summary, _rds = get_rds_sections(names, tags)
    rds_limits_results = rds_limits.run().results

    assert rds_limits.cache_interval == 300
    assert rds_limits.period == 600
    assert rds_limits.name == "rds_limits"

    assert len(rds_limits_results) == 1

    rds_limits_result = rds_limits_results[0]
    assert rds_limits_result.piggyback_hostname == ACCOUNT_HOST
    assert len(rds_limits_result.content) == 15


@pytest.mark.parametrize("names,tags,found_instances", rds_params)
def test_agent_aws_rds_summary(
    get_rds_sections: RDSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    _rds_limits, rds_summary, _rds = get_rds_sections(names, tags)
    rds_summary_results = rds_summary.run().results

    assert rds_summary.cache_interval == 300
    assert rds_summary.period == 600
    assert rds_summary.name == "rds_summary"

    account_results = [r for r in rds_summary_results if r.piggyback_hostname == ACCOUNT_HOST]
    if found_instances:
        assert len(account_results) == 1
        assert len(account_results[0].content) == len(found_instances)
    else:
        assert len(account_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", rds_params)
def test_agent_aws_rds(
    get_rds_sections: RDSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    _rds_limits, rds_summary, rds = get_rds_sections(names, tags)
    rds_summary.run()
    rds_results = rds.run().results

    assert rds.cache_interval == 300
    assert rds.period == 600
    assert rds.name == "rds"

    # 21 metrics per instance, each instance on its own host
    assert {result.piggyback_hostname: len(result.content) for result in rds_results} == {
        INSTANCE_HOSTS[instance]: 21 for instance in found_instances
    }


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (TagsImportPatternOption.import_all, ["Key-0", "Key-1", "Key-2"]),
        (r".*-1$", ["Key-1"]),
        (TagsImportPatternOption.ignore_all, []),
    ],
)
def test_agent_aws_rds_tags_are_filtered(
    get_rds_sections: RDSSections,
    tag_import: TagsOption,
    expected_tags: list[str],
) -> None:
    _rds_limits, rds_summary, rds = get_rds_sections(tag_import=tag_import)
    rds_summary.run()
    rds_results = rds.run().results

    # We assume all instances follow the same schema so we don't repeat the test n times
    row = rds_results[0].content[0]
    assert list(row["TagsForCmkLabels"].keys()) == expected_tags


def test_agent_aws_rds_summary_reaches_each_instance_host_with_only_its_instance(
    get_rds_sections: RDSSections,
) -> None:
    _rds_limits, rds_summary, _rds = get_rds_sections()

    rds_summary_results = rds_summary.run().results

    assert {
        result.piggyback_hostname: [
            (instance["DBInstanceIdentifier"], instance.get(ON_INSTANCE_HOST))
            for instance in result.content
        ]
        for result in rds_summary_results
        if result.piggyback_hostname != ACCOUNT_HOST
    } == {
        INSTANCE_HOSTS["DBInstanceIdentifier-0"]: [("DBInstanceIdentifier-0", True)],
        INSTANCE_HOSTS["DBInstanceIdentifier-1"]: [("DBInstanceIdentifier-1", True)],
        INSTANCE_HOSTS["DBInstanceIdentifier-2"]: [("DBInstanceIdentifier-2", True)],
    }


def test_agent_aws_rds_summary_on_the_account_host_has_no_instance_host_marker(
    get_rds_sections: RDSSections,
) -> None:
    _rds_limits, rds_summary, _rds = get_rds_sections()

    rds_summary_results = rds_summary.run().results

    account_instances = [r for r in rds_summary_results if r.piggyback_hostname == ACCOUNT_HOST][
        0
    ].content
    assert [ON_INSTANCE_HOST in instance for instance in account_instances] == [False] * 3


_TAGS = {
    "cmk/aws/tag/Key-0": "Value-0",
    "cmk/aws/tag/Key-1": "Value-1",
    "cmk/aws/tag/Key-2": "Value-2",
}


def test_agent_aws_rds_instance_hosts_get_the_resource_labels(
    get_rds_sections: RDSSections,
) -> None:
    _rds_limits, rds_summary, _rds = get_rds_sections()

    results = rds_summary.run().results

    # The third instance has no tags.
    assert {
        result.piggyback_hostname: result.piggyback_host_labels
        for result in results
        if result.piggyback_hostname != ACCOUNT_HOST
    } == {
        INSTANCE_HOSTS[f"DBInstanceIdentifier-{i}"]: {
            "cmk/aws/service": "rds",
            "cmk/aws/name": f"DBInstanceIdentifier-{i}",
            "cmk/aws/resource_id": f"DbiResourceId-{i}",
            "cmk/aws/region": "region",
            "cmk/aws/arn": f"DBInstanceArn-{i}",
            **(_TAGS if i < 2 else {}),
        }
        for i in range(3)
    }


def test_agent_aws_rds_metrics_carry_the_labels_of_their_instance_host(
    get_rds_sections: RDSSections,
) -> None:
    _rds_limits, rds_summary, rds = get_rds_sections()
    summary_labels = {
        result.piggyback_hostname: result.piggyback_host_labels
        for result in rds_summary.run().results
        if result.piggyback_hostname != ACCOUNT_HOST
    }

    results = rds.run().results

    assert {
        result.piggyback_hostname: result.piggyback_host_labels for result in results
    } == summary_labels
