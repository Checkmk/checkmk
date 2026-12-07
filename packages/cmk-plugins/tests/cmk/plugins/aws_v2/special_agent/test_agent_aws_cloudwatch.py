#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Callable, Iterator, Mapping, Sequence

import pytest

from cmk.plugins.aws_v2.special_agent.config import (
    AWSConfig,
    NamingConvention,
    NonEC2PiggybackTemplate,
)
from cmk.plugins.aws_v2.special_agent.hosts import TargetHost
from cmk.plugins.aws_v2.special_agent.sections.cloudwatch import (
    CloudwatchAlarms,
    CloudwatchAlarmsLimits,
)
from cmk.plugins.aws_v2.special_agent.sections.core import ResultDistributor

from .agent_aws_fake_clients import as_client, CloudwatchDescribeAlarmsIB, FakeCloudwatchClient

ACCOUNT_HOST = TargetHost("aws_account_123456789012")

CreateCloudwatchAlarmSections = Callable[
    [object | None], tuple[CloudwatchAlarmsLimits, CloudwatchAlarms]
]


@pytest.fixture()
def get_cloudwatch_alarms_sections() -> CreateCloudwatchAlarmSections:
    def _create_cloudwatch_alarms_sections(
        alarm_names: object | None,
    ) -> tuple[CloudwatchAlarmsLimits, CloudwatchAlarms]:
        region = "region"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
        ).for_account("123456789012")
        config.add_single_service_config("cloudwatch_alarms", alarm_names)

        fake_cloudwatch_client = as_client(FakeCloudwatchClient())

        distributor = ResultDistributor()

        # TODO: FakeCloudwatchClient shoud actually subclass CloudWatchClient, etc.
        cloudwatch_alarms_limits = CloudwatchAlarmsLimits(
            fake_cloudwatch_client,
            region,
            config,
            distributor,
        )
        cloudwatch_alarms = CloudwatchAlarms(fake_cloudwatch_client, region, config)

        distributor.add(cloudwatch_alarms_limits.name, cloudwatch_alarms)
        return cloudwatch_alarms_limits, cloudwatch_alarms

    return _create_cloudwatch_alarms_sections


class AlarmsPaginator:
    def __init__(self, alarms: Sequence[Mapping[str, object]]) -> None:
        self._alarms = alarms

    def paginate(self, **kwargs: object) -> Iterator[Mapping[str, object]]:  # noqa: ARG002
        yield {"MetricAlarms": self._alarms}


class AlarmsClient:
    def __init__(self, amount: int) -> None:
        self._alarms = CloudwatchDescribeAlarmsIB.create_instances(amount=amount)
        self.alarm_listings = 0

    def get_paginator(self, api_call: str) -> AlarmsPaginator:
        assert api_call == "describe_alarms"
        self.alarm_listings += 1
        return AlarmsPaginator(self._alarms)


@pytest.mark.parametrize("amount", [pytest.param(0, id="no alarms"), pytest.param(2, id="alarms")])
def test_cloudwatch_alarms_do_not_describe_alarms_again_after_limits(amount: int) -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("cloudwatch_alarms", None)
    client = AlarmsClient(amount)
    distributor = ResultDistributor()
    alarms_limits = CloudwatchAlarmsLimits(as_client(client), "region", config, distributor)
    alarms = CloudwatchAlarms(as_client(client), "region", config)
    distributor.add(alarms_limits.name, alarms)

    alarms_limits.run()
    alarms.run()

    assert client.alarm_listings == 1


cloudwatch_params: list[tuple[list[str] | None, int]] = [
    (None, 2),
    ([], 2),
    (["AlarmName-0"], 1),
    (["not found"], 1),
    (["AlarmName-0", "too many"], 1),
    (["AlarmName-0", "AlarmName-1"], 2),
    (["AlarmName-0", "AlarmName-1", "too many"], 2),
]


@pytest.mark.parametrize("alarm_names,amount_alarms", cloudwatch_params)
def test_agent_aws_cloudwatch_alarms_limits(
    get_cloudwatch_alarms_sections: CreateCloudwatchAlarmSections,
    alarm_names: list[str] | None,
    amount_alarms: int,  # noqa: ARG001
) -> None:
    cloudwatch_alarms_limits, _cloudwatch_alarms = get_cloudwatch_alarms_sections(alarm_names)
    cloudwatch_alarms_limits_results = cloudwatch_alarms_limits.run().results

    assert cloudwatch_alarms_limits.cache_interval == 300
    assert cloudwatch_alarms_limits.period == 600
    assert cloudwatch_alarms_limits.name == "cloudwatch_alarms_limits"

    assert len(cloudwatch_alarms_limits_results) == 1
    cloudwatch_alarms_limits_result = cloudwatch_alarms_limits_results[0]
    assert cloudwatch_alarms_limits_result.piggyback_hostname == ACCOUNT_HOST

    assert len(cloudwatch_alarms_limits_result.content) == 1
    cloudwatch_alarms_limits_content = cloudwatch_alarms_limits_result.content[0]
    assert cloudwatch_alarms_limits_content.key == "cloudwatch_alarms"
    assert cloudwatch_alarms_limits_content.title == "CloudWatch Alarms"
    assert cloudwatch_alarms_limits_content.limit == 5000
    assert cloudwatch_alarms_limits_content.amount == 2


@pytest.mark.parametrize("alarm_names,amount_alarms", cloudwatch_params)
def test_agent_aws_cloudwatch_alarms(
    get_cloudwatch_alarms_sections: CreateCloudwatchAlarmSections,
    alarm_names: list[str] | None,
    amount_alarms: int,
) -> None:
    cloudwatch_alarms_limits, cloudwatch_alarms = get_cloudwatch_alarms_sections(alarm_names)
    _cloudwatch_alarms_limits_results = cloudwatch_alarms_limits.run().results
    cloudwatch_alarms_results = cloudwatch_alarms.run().results

    assert cloudwatch_alarms.cache_interval == 300
    assert cloudwatch_alarms.period == 600
    assert cloudwatch_alarms.name == "cloudwatch_alarms"

    assert len(cloudwatch_alarms_results) == 1
    cloudwatch_alarms_result = cloudwatch_alarms_results[0]
    assert cloudwatch_alarms_result.piggyback_hostname == ACCOUNT_HOST
    assert len(cloudwatch_alarms_result.content) == amount_alarms


@pytest.mark.parametrize("alarm_names,amount_alarms", cloudwatch_params)
def test_agent_aws_cloudwatch_alarms_without_limits(
    get_cloudwatch_alarms_sections: CreateCloudwatchAlarmSections,
    alarm_names: list[str] | None,
    amount_alarms: int,
) -> None:
    _cloudwatch_alarms_limits, cloudwatch_alarms = get_cloudwatch_alarms_sections(alarm_names)
    cloudwatch_alarms_results = cloudwatch_alarms.run().results

    assert cloudwatch_alarms.cache_interval == 300
    assert cloudwatch_alarms.period == 600
    assert cloudwatch_alarms.name == "cloudwatch_alarms"

    assert len(cloudwatch_alarms_results) == 1
    cloudwatch_alarms_result = cloudwatch_alarms_results[0]
    assert cloudwatch_alarms_result.piggyback_hostname == ACCOUNT_HOST
    assert len(cloudwatch_alarms_result.content) == amount_alarms
