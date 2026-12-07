#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args

from cmk.plugins.aws_v2.special_agent.config import (
    AWSConfig,
    NamingConvention,
    NonEC2PiggybackTemplate,
)
from cmk.plugins.aws_v2.special_agent.hosts import TargetHost
from cmk.plugins.aws_v2.special_agent.sections.costs_and_usage import CostsAndUsage

from .agent_aws_fake_clients import as_client, CEGetCostsAndUsageIB

ACCOUNT_HOST = TargetHost("aws_account_123456789012")


class FakeCEClient:
    def get_cost_and_usage(
        self,
        TimePeriod: object,  # noqa: ARG002
        Granularity: object,  # noqa: ARG002
        Metrics: object,  # noqa: ARG002
        GroupBy: object,  # noqa: ARG002
    ) -> dict[str, object]:
        return {
            "NextPageToken": "string",
            "GroupDefinitions": [
                {"Type": "'DIMENSION' | 'TAG'", "Key": "string"},
            ],
            "ResultsByTime": CEGetCostsAndUsageIB.create_instances(amount=1),
        }


def test_agent_aws_costs_and_usage() -> None:
    region = "us-east-1"
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")

    # TODO: FakeECClient shoud actually subclass ECClient.
    ce = CostsAndUsage(as_client(FakeCEClient()), region, config)
    ce_results = ce.run().results

    assert ce.name == "costs_and_usage"
    assert len(ce_results) == 1
    ce_result = ce_results[0]
    assert ce_result.piggyback_hostname == ACCOUNT_HOST
