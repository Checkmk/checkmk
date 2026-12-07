#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Mapping, Sequence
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
from cmk.plugins.aws_v2.special_agent.sections.core import (
    AWSColleagueContents,
    ResultDistributor,
)
from cmk.plugins.aws_v2.special_agent.sections.ebs import EBS, EBSLimits, EBSSummary
from cmk.plugins.aws_v2.special_agent.sections.ec2 import EC2Summary

from .agent_aws_fake_clients import (
    as_client,
    EC2DescribeInstancesIB,
    EC2DescribeSnapshotsIB,
    EC2DescribeVolumesIB,
    EC2DescribeVolumeStatusIB,
    FakeCloudwatchClient,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")


class FakeEC2Client:
    def describe_instances(
        self,
        Filters: object = None,  # noqa: ARG002
        InstanceIds: object = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        return {
            "Reservations": [
                {
                    "Groups": [
                        {"GroupName": "string", "GroupId": "string"},
                    ],
                    "Instances": EC2DescribeInstancesIB.create_instances(amount=2),
                    "OwnerId": "string",
                    "RequesterId": "string",
                    "ReservationId": "string",
                },
            ],
            "NextToken": "string",
        }

    def describe_snapshots(self, OwnerIds: object = None) -> Mapping[str, object]:  # noqa: ARG002
        return {
            "Snapshots": EC2DescribeSnapshotsIB.create_instances(amount=3),
            "NextToken": "string",
        }

    def describe_volumes(
        self,
        VolumeIds: object = None,  # noqa: ARG002
        Filters: object = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        return {
            "Volumes": EC2DescribeVolumesIB.create_instances(amount=3),
            "NextToken": "string",
        }

    def describe_volume_status(
        self,
        VolumeIds: object = None,  # noqa: ARG002
        Filters: object = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        return {
            "VolumeStatuses": EC2DescribeVolumeStatusIB.create_instances(amount=3),
            "NextToken": "string",
        }


class FakeEC2ClientWithUnattachedVolumes(FakeEC2Client):
    @override
    def describe_volumes(
        self,
        VolumeIds: object = None,
        Filters: object = None,
    ) -> Mapping[str, object]:
        volumes = EC2DescribeVolumesIB.create_instances(amount=3)
        for volume in volumes:
            volume["Attachments"] = []
        return {"Volumes": volumes, "NextToken": "string"}


EBSectionsOut = tuple[EC2Summary, EBSLimits, EBSSummary, EBS]


class EBSSections(Protocol):
    def __call__(
        self,
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
        ec2_client: FakeEC2Client | None = None,
    ) -> EBSectionsOut: ...


@pytest.fixture()
def get_ebs_sections() -> EBSSections:
    def _create_ebs_sections(
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
        ec2_client: FakeEC2Client | None = None,
    ) -> EBSectionsOut:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("ebs_names", names)
        config.add_service_tags("ebs_tags", tags)
        config.add_single_service_config("ec2_names", None)
        config.add_service_tags("ec2_tags", ([], []))

        fake_ec2_client = FakeEC2Client() if ec2_client is None else ec2_client
        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeEC2Client shoud actually subclass EC2Client, etc.
        ec2_summary = EC2Summary(as_client(fake_ec2_client), region, config, distributor)
        ebs_limits = EBSLimits(as_client(fake_ec2_client), region, config, distributor)
        ebs_summary = EBSSummary(as_client(fake_ec2_client), region, config, distributor)
        ebs = EBS(fake_cloudwatch_client, region, config)

        distributor.add(ec2_summary.name, ebs_summary)
        distributor.add(ebs_limits.name, ebs_summary)
        distributor.add(ebs_summary.name, ebs)
        return ec2_summary, ebs_limits, ebs_summary, ebs

    return _create_ebs_sections


ebs_params = [
    (None, (None, None), 3),
    (None, (["Key-0"], ["Value-0"]), 3),
    (None, (["Key-0"], ["Value-X"]), 0),
    (None, (["Key-X"], ["Value-X"]), 0),
    (None, (["Key-0", "Key-0"], ["Value-0", "Value-X"]), 3),
    (["VolumeId-0"], (None, None), 1),
    (["VolumeId-0", "VolumeId-1"], (None, None), 2),
    (["VolumeId-0", "Foobar"], (None, None), 1),
    (["VolumeId-0", "VolumeId-1", "Foobar"], (None, None), 2),
    (["Foo", "Bar"], (None, None), 0),
]


@pytest.mark.parametrize("names,tags,found_ebs", ebs_params)
def test_agent_aws_ebs_limits(
    get_ebs_sections: EBSSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_ebs: int,  # noqa: ARG001
) -> None:
    ec2_summary, ebs_limits, _ebs_summary, _ebs = get_ebs_sections(names, tags)
    _ec2_summary_results = ec2_summary.run().results
    ebs_limits_results = ebs_limits.run().results

    assert ebs_limits.cache_interval == 300
    assert ebs_limits.period == 600
    assert ebs_limits.name == "ebs_limits"

    assert len(ebs_limits_results) == 1

    ebs_limits_result = ebs_limits_results[0]
    assert ebs_limits_result.piggyback_hostname == ACCOUNT_HOST
    assert len(ebs_limits_result.content) == 10

    for limit in ebs_limits_result.content:
        assert limit.key in [
            "block_store_snapshots",
            "block_store_space_standard",
            "block_store_space_io1",
            "block_store_iops_io1",
            "block_store_space_io2",
            "block_store_iops_io2",
            "block_store_space_gp2",
            "block_store_space_gp3",
            "block_store_space_sc1",
            "block_store_space_st1",
        ]


class FakeEC2ClientWithProvisionedIops(FakeEC2Client):
    @override
    def describe_volumes(
        self,
        VolumeIds: object = None,
        Filters: object = None,
    ) -> Mapping[str, object]:
        return {
            "Volumes": [
                {"VolumeType": "io1", "Size": 10, "Iops": 500},
                {"VolumeType": "io1", "Size": 20, "Iops": 700},
                {"VolumeType": "io2", "Size": 30, "Iops": 900},
            ]
        }


def test_agent_aws_ebs_limits_count_the_iops_of_provisioned_volumes(
    get_ebs_sections: EBSSections,
) -> None:
    _ec2_summary, ebs_limits, _ebs_summary, _ebs = get_ebs_sections(
        None, (None, None), ec2_client=FakeEC2ClientWithProvisionedIops()
    )

    amounts = {limit.key: limit.amount for limit in ebs_limits.run().results[0].content}

    assert amounts["block_store_space_io1"] == 30
    assert amounts["block_store_iops_io1"] == 1200
    assert amounts["block_store_space_io2"] == 30
    assert amounts["block_store_iops_io2"] == 900


@pytest.mark.parametrize("names,tags,found_ebs", ebs_params)
def test_agent_aws_ebs_summary(
    get_ebs_sections: EBSSections,
    names: list[str] | None,
    tags: OverallTags,
    found_ebs: int,
) -> None:
    ec2_summary, ebs_limits, ebs_summary, _ebs = get_ebs_sections(names, tags)
    _ec2_summary_results = ec2_summary.run().results
    _ebs_limits_results = ebs_limits.run().results
    ebs_summary_results = ebs_summary.run().results

    assert ebs_summary.cache_interval == 300
    assert ebs_summary.period == 600
    assert ebs_summary.name == "ebs_summary"

    assert len(ebs_summary_results) == found_ebs


@pytest.mark.parametrize("names,tags,found_ebs", ebs_params)
def test_agent_aws_ebs(
    get_ebs_sections: EBSSections,
    names: list[str] | None,
    tags: OverallTags,
    found_ebs: int,
) -> None:
    ec2_summary, ebs_limits, ebs_summary, ebs = get_ebs_sections(names, tags)
    _ec2_summary_results = ec2_summary.run().results
    _ebs_limits_results = ebs_limits.run().results
    _ebs_summary_results = ebs_summary.run().results
    ebs_results = ebs.run().results

    assert ebs.cache_interval == 300
    assert ebs.period == 600
    assert ebs.name == "ebs"

    assert len(ebs_results) == found_ebs

    for result in ebs_results:
        # Y (len results) == 6 (metrics) * X (buckets)
        # But: 5 metrics for all volume types
        assert len(result.content) >= 5


class FakeEC2ClientWithoutVolumes(FakeEC2Client):
    def __init__(self) -> None:
        self.volume_descriptions = 0

    @override
    def describe_volumes(
        self,
        VolumeIds: object = None,
        Filters: object = None,
    ) -> Mapping[str, object]:
        self.volume_descriptions += 1
        return {"Volumes": []}


def test_ebs_summary_does_not_describe_volumes_again_when_limits_found_none(
    get_ebs_sections: EBSSections,
) -> None:
    client = FakeEC2ClientWithoutVolumes()
    _ec2_summary, ebs_limits, ebs_summary, _ebs = get_ebs_sections(
        None, (None, None), ec2_client=client
    )

    ebs_limits.run()
    ebs_summary.run()

    assert client.volume_descriptions == 1


class FakeEC2ClientWithManyVolumes(FakeEC2Client):
    def __init__(self, amount: int) -> None:
        self._volumes = EC2DescribeVolumesIB.create_instances(amount=amount)
        self.status_request_sizes: list[int] = []

    @override
    def describe_volumes(
        self,
        VolumeIds: object = None,
        Filters: object = None,
    ) -> Mapping[str, object]:
        return {"Volumes": self._volumes}

    @override
    def describe_volume_status(
        self,
        VolumeIds: object = None,
        Filters: object = None,
    ) -> Mapping[str, object]:
        assert isinstance(VolumeIds, list)
        self.status_request_sizes.append(len(VolumeIds))
        return {
            "VolumeStatuses": [
                {"VolumeId": volume_id, "VolumeStatus": {"Status": f"status of {volume_id}"}}
                for volume_id in VolumeIds
            ]
        }


def test_ebs_summary_fetches_the_status_of_100_volumes_per_request(
    get_ebs_sections: EBSSections,
) -> None:
    client = FakeEC2ClientWithManyVolumes(amount=150)
    _ec2_summary, _ebs_limits, ebs_summary, _ebs = get_ebs_sections(
        None, (None, None), ec2_client=client
    )

    volumes = ebs_summary.get_live_data(AWSColleagueContents((None, {}), 0.0))

    assert client.status_request_sizes == [100, 50]
    assert len(volumes) == 150
    assert all(
        volume["VolumeStatus"] == {"Status": f"status of {volume_id}"}
        for volume_id, volume in volumes.items()
    )


def test_agent_aws_ebs_summary_without_limits(
    get_ebs_sections: EBSSections,
) -> None:
    ec2_summary, _ebs_limits, ebs_summary, _ebs = get_ebs_sections(None, (None, None))
    _ec2_summary_results = ec2_summary.run().results
    ebs_summary_results = ebs_summary.run().results

    assert ebs_summary.cache_interval == 300
    assert ebs_summary.period == 600
    assert ebs_summary.name == "ebs_summary"

    assert len(ebs_summary_results) == 3


def test_agent_aws_ebs_without_limits(get_ebs_sections: EBSSections) -> None:
    ec2_summary, _ebs_limits, ebs_summary, ebs = get_ebs_sections(None, (None, None))
    _ec2_summary_results = ec2_summary.run().results
    _ebs_summary_results = ebs_summary.run().results
    ebs_results = ebs.run().results

    assert ebs.cache_interval == 300
    assert ebs.period == 600
    assert ebs.name == "ebs"

    assert len(ebs_results) == 3

    for result in ebs_results:
        # Y (len results) == 6 (metrics) * X (buckets)
        # But: 5 metrics for all volume types
        assert len(result.content) >= 5


# The fake attaches VolumeId-N to InstanceId-N, and only instances 0 and 1 are monitored.
@pytest.mark.parametrize(
    ("volume_id", "expected_host"),
    [
        pytest.param(
            "VolumeId-0", "PrivateIpAddress-0-region-InstanceId-0", id="monitored instance"
        ),
        pytest.param("VolumeId-2", ACCOUNT_HOST, id="instance not monitored"),
    ],
)
def test_agent_aws_ebs_volume_goes_to_its_instance_host_if_the_instance_is_monitored(
    get_ebs_sections: EBSSections, volume_id: str, expected_host: str
) -> None:
    ec2_summary, _ebs_limits, ebs_summary, _ebs = get_ebs_sections(None, (None, None))
    ec2_summary.run()

    ebs_summary_results = ebs_summary.run().results

    host_by_volume = {
        volume["VolumeId"]: result.piggyback_hostname
        for result in ebs_summary_results
        for volume in result.content
    }
    assert host_by_volume[volume_id] == expected_host


def test_agent_aws_ebs_metrics_of_an_unmonitored_instance_keep_the_empty_label(
    get_ebs_sections: EBSSections,
) -> None:
    ec2_summary, _ebs_limits, ebs_summary, ebs = get_ebs_sections(None, (None, None))
    ec2_summary.run()
    ebs_summary.run()

    ebs_results = ebs.run().results

    assert {
        row["Label"]
        for result in ebs_results
        if result.piggyback_hostname == ACCOUNT_HOST
        for row in result.content
    } == {""}


def test_agent_aws_ebs_drops_volumes_without_attachments(get_ebs_sections: EBSSections) -> None:
    ec2_summary, _ebs_limits, ebs_summary, _ebs = get_ebs_sections(
        None, (None, None), ec2_client=FakeEC2ClientWithUnattachedVolumes()
    )
    ec2_summary.run()

    ebs_summary_results = ebs_summary.run().results

    assert ebs_summary_results == []


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (TagsImportPatternOption.import_all, ["Key-0", "Key-1", "Key-2"]),
        (r".*-1$", ["Key-1"]),
        (TagsImportPatternOption.ignore_all, []),
    ],
)
def test_agent_aws_ebs_filters_tags(
    get_ebs_sections: EBSSections,
    tag_import: TagsOption,
    expected_tags: Sequence[str],
) -> None:
    _ec2_summary, _ebs_limits, ebs_summary, _ebs = get_ebs_sections(None, (None, None), tag_import)
    ebs_summary_results = ebs_summary.run().results
    ebs_summary_result = ebs_summary_results[0]

    for result in ebs_summary_result.content:
        assert list(result["TagsForCmkLabels"].keys()) == expected_tags
