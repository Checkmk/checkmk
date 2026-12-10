#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from argparse import Namespace as Args
from collections.abc import Mapping, Sequence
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
from cmk.plugins.aws_v2.special_agent.sections.core import ResultDistributor
from cmk.plugins.aws_v2.special_agent.sections.glacier import (
    Glacier,
    GlacierLimits,
    GlacierSummary,
)

from .agent_aws_fake_clients import as_client, GlacierListTagsInstancesIB, GlacierListVaultsIB

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
VAULT_HOSTS = [
    TargetHost("aws_glacier_vault_VaultName-0_3ab60b8f"),
    TargetHost("aws_glacier_vault_VaultName-1_d9bec7ab"),
    TargetHost("aws_glacier_vault_VaultName-2_00264a11"),
    TargetHost("aws_glacier_vault_VaultName-3_2538f091"),
]


class FakeGlacierClient:
    def list_vaults(self) -> Mapping[str, object]:
        return {"VaultList": GlacierListVaultsIB.create_instances(amount=4), "Marker": "string"}

    def list_tags_for_vault(self, vaultName: str = "") -> Mapping[str, object]:
        if vaultName == "VaultName-0":
            return {
                "Tags": GlacierListTagsInstancesIB.create_instances(amount=1),
            }
        if vaultName == "VaultName-1":
            return {
                "Tags": GlacierListTagsInstancesIB.create_instances(amount=2),
            }
        return {"Tags": {}}


GlacierSections = tuple[GlacierLimits, GlacierSummary, Glacier]


class GetGlacierSections(Protocol):
    def __call__(
        self,
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> GlacierSections: ...


class FakeEmptyGlacierClient:
    def __init__(self) -> None:
        self.vault_listings = 0

    def list_vaults(self) -> Mapping[str, object]:
        self.vault_listings += 1
        return {"VaultList": []}


def test_glacier_summary_does_not_list_vaults_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("glacier_names", None)
    config.add_service_tags("glacier_tags", (None, None))
    client = FakeEmptyGlacierClient()
    distributor = ResultDistributor()
    glacier_limits = GlacierLimits(as_client(client), "region", config, distributor)
    glacier_summary = GlacierSummary(as_client(client), "region", config, distributor)
    distributor.add(glacier_limits.name, glacier_summary)

    glacier_limits.run()
    glacier_summary.run()

    assert client.vault_listings == 1


@pytest.fixture()
def get_glacier_sections() -> GetGlacierSections:
    def _create_glacier_sections(
        names: object | None = None,
        tags: OverallTags = (None, None),
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> GlacierSections:
        region = "eu-central-1"
        config = AWSConfig(
            "hostname",
            Args(),
            ([], []),
            NamingConvention.ip_region_instance,
            NonEC2PiggybackTemplate.LONG,
            tag_import,
        ).for_account("123456789012")
        config.add_single_service_config("glacier_names", names)
        config.add_service_tags("glacier_tags", tags)

        fake_glacier_client = as_client(FakeGlacierClient())

        distributor = ResultDistributor()

        # TODO: FakeGlacierClient should actually subclass GlacierClient, etc.
        glacier_limits = GlacierLimits(fake_glacier_client, region, config, distributor)
        glacier_summary = GlacierSummary(fake_glacier_client, region, config, distributor)
        glacier = Glacier(fake_glacier_client, region, config)

        distributor.add(glacier_limits.name, glacier_summary)
        distributor.add(glacier_summary.name, glacier)
        return glacier_limits, glacier_summary, glacier

    return _create_glacier_sections


glacier_params = [
    (None, (None, None), 4),
    (["VaultName-0"], (None, None), 1),
    (["Uuuups"], (None, None), 0),
    (["VaultName-0", "VaultName-1"], (None, None), 2),
    (["VaultName-0", "VaultName-1", "VaultName-2"], (None, None), 3),
    (["VaultName-0", "VaultName-1", "VaultName-2", "string4"], (None, None), 3),
    (["VaultName-0", "VaultName-1", "VaultName-2", "FOOBAR"], (None, None), 3),
    (None, (["Tag-1"], ["Value-0"]), 0),
    (None, (["Tag-1"], ["Value-1"]), 1),
    (None, (["Tag-0"], ["Value-0"]), 2),
    (None, (["Tag-0", "Tag-0"], ["Value-0", "Value-1"]), 2),
    (None, (["Tag-0", "Tag-0"], ["Value-0", "Value-1"]), 2),
]


@pytest.mark.parametrize("names,tags,amount_vaults", glacier_params)
def test_agent_aws_glacier_limits(
    get_glacier_sections: GetGlacierSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    amount_vaults: int,  # noqa: ARG001
) -> None:
    glacier_limits, _glacier_summary, _glacier = get_glacier_sections(names, tags)
    glacier_limits_results = glacier_limits.run().results
    assert glacier_limits.name == "glacier_limits"

    glacier_limits_result = glacier_limits_results[0]
    assert glacier_limits_result.piggyback_hostname == ACCOUNT_HOST
    assert len(glacier_limits_results) == 1

    glacier_limits_content = glacier_limits_result.content[0]
    assert glacier_limits_content.key == "number_of_vaults"
    assert glacier_limits_content.title == "Vaults"
    assert glacier_limits_content.limit == 1000
    assert glacier_limits_content.amount == 4


@pytest.mark.parametrize("names,tags,amount_vaults", glacier_params)
def test_agent_aws_glacier_summary(
    get_glacier_sections: GetGlacierSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    amount_vaults: int,
) -> None:
    glacier_limits, glacier_summary, _glacier = get_glacier_sections(names, tags)
    glacier_limits.run()
    glacier_results = glacier_summary.run().results

    assert glacier_summary.name == "glacier_summary"

    if amount_vaults:
        assert len(glacier_results) == 1
        glacier_result = glacier_results[0]
        assert glacier_result.piggyback_hostname == ACCOUNT_HOST
        assert len(glacier_result.content) == amount_vaults
        assert "Tagging" in glacier_result.content[0]
    else:
        assert not glacier_results


@pytest.mark.parametrize("names,tags,amount_vaults", glacier_params)
def test_agent_aws_glacier_summary_without_limits(
    get_glacier_sections: GetGlacierSections,
    names: Sequence[str] | None,
    tags: OverallTags,
    amount_vaults: int,
) -> None:
    _glacier_limits, glacier_summary, _glacier = get_glacier_sections(names, tags)
    glacier_results = glacier_summary.run().results

    assert glacier_summary.name == "glacier_summary"

    if amount_vaults:
        assert len(glacier_results) == 1
        glacier_result = glacier_results[0]
        assert glacier_result.piggyback_hostname == ACCOUNT_HOST
        assert len(glacier_result.content) == amount_vaults
        assert "Tagging" in glacier_result.content[0]
    else:
        assert not glacier_results


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (
            TagsImportPatternOption.import_all,
            {"VaultName-0": ["Tag-0"], "VaultName-1": ["Tag-0", "Tag-1"]},
        ),
        (r".*-1$", {"VaultName-1": ["Tag-1"]}),
        (TagsImportPatternOption.ignore_all, {}),
    ],
)
def test_agent_aws_glacier_filters_tags(
    get_glacier_sections: GetGlacierSections,
    tag_import: TagsOption,
    expected_tags: dict[str, list[str]],
) -> None:
    glacier_limits, glacier_summary, _glacier = get_glacier_sections(tag_import=tag_import)
    glacier_limits.run()
    glacier_results = glacier_summary.run().results

    assert glacier_results
    for result in glacier_results:
        assert result.content
        for row in result.content:
            assert list(row["TagsForCmkLabels"].keys()) == expected_tags.get(row["VaultName"], [])


def test_agent_aws_glacier_puts_each_vault_on_its_own_host(
    get_glacier_sections: GetGlacierSections,
) -> None:
    _glacier_limits, glacier_summary, glacier = get_glacier_sections()
    glacier_summary.run()

    glacier_results = glacier.run().results

    assert {
        result.piggyback_hostname: [vault["VaultName"] for vault in result.content]
        for result in glacier_results
    } == {VAULT_HOSTS[i]: [f"VaultName-{i}"] for i in range(4)}


def test_agent_aws_glacier_vault_hosts_get_the_resource_labels(
    get_glacier_sections: GetGlacierSections,
) -> None:
    _glacier_limits, glacier_summary, glacier = get_glacier_sections()
    glacier_summary.run()

    glacier_results = glacier.run().results

    # Only the first two vaults have tags.
    tags = [
        {"cmk/aws/tag/Tag-0": "Value-0"},
        {"cmk/aws/tag/Tag-0": "Value-0", "cmk/aws/tag/Tag-1": "Value-1"},
        {},
        {},
    ]
    assert {
        result.piggyback_hostname: result.piggyback_host_labels for result in glacier_results
    } == {
        VAULT_HOSTS[i]: {
            "cmk/aws/service": "glacier",
            "cmk/aws/name": f"VaultName-{i}",
            "cmk/aws/resource_id": f"VaultName-{i}",
            "cmk/aws/region": "eu-central-1",
            "cmk/aws/arn": f"VaultARN-{i}",
            **tags[i],
        }
        for i in range(4)
    }


def test_agent_aws_glacier_creates_no_vault_host_without_vaults(
    get_glacier_sections: GetGlacierSections,
) -> None:
    _glacier_limits, glacier_summary, glacier = get_glacier_sections(names=["Uuuups"])
    glacier_summary.run()

    glacier_results = glacier.run().results

    assert not glacier_results
