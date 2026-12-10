#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import json
from argparse import Namespace as Args
from collections.abc import Mapping, Sequence
from typing import Literal, Protocol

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
from cmk.plugins.aws_v2.special_agent.sections.wafv2 import (
    _get_wafv2_web_acls,
    WAFV2Limits,
    WAFV2Summary,
    WAFV2WebACL,
)

from .agent_aws_fake_clients import (
    as_client,
    FakeCloudwatchClient,
    WAFV2GetWebACLIB,
    WAFV2ListOperationIB,
    WAFV2ListTagsForResourceIB,
)

ACCOUNT_HOST = TargetHost("aws_account_123456789012")
WEB_ACL_HOSTS = {
    "Name-0": TargetHost("aws_wafv2_webacl_Name-0_49b6d4cd"),
    "Name-1": TargetHost("aws_wafv2_webacl_Name-1_d46b8ee2"),
    "Name-2": TargetHost("aws_wafv2_webacl_Name-2_95d4148b"),
}


class FakeWAFV2Client:
    def __init__(self) -> None:
        self._web_acls = WAFV2GetWebACLIB.create_instances(amount=3)

    def list_web_acls(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"WebACLs": WAFV2ListOperationIB.create_instances(amount=3)}

    def list_rule_groups(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"RuleGroups": WAFV2ListOperationIB.create_instances(amount=4)}

    def list_ip_sets(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"IPSets": WAFV2ListOperationIB.create_instances(amount=5)}

    def list_regex_pattern_sets(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"RegexPatternSets": WAFV2ListOperationIB.create_instances(amount=6)}

    def get_web_acl(
        self,
        Name: str | None = None,
        Scope: str | None = None,  # noqa: ARG002
        Id: str | None = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        assert Name is not None
        idx = int(Name[-1])
        return {"WebACL": self._web_acls[idx], "LockToken": "string"}

    def list_tags_for_resource(self, ResourceARN: str | None = None) -> Mapping[str, object]:
        tags: Mapping[str, object]
        if ResourceARN == "ARN-2":  # the third Web ACL has no tags
            tags = {}
        else:
            tags = WAFV2ListTagsForResourceIB.create_instances(amount=3)[0]
        return {"TagInfoForResource": tags, "NextMarker": "string"}


class FakeEmptyWAFV2Client:
    def __init__(self) -> None:
        self.web_acl_listings = 0

    def list_web_acls(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        self.web_acl_listings += 1
        return {"WebACLs": []}

    def list_rule_groups(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"RuleGroups": []}

    def list_ip_sets(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"IPSets": []}

    def list_regex_pattern_sets(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"RegexPatternSets": []}


def test_wafv2_summary_does_not_list_web_acls_again_when_limits_found_none() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")
    config.add_single_service_config("wafv2_names", None)
    config.add_service_tags("wafv2_tags", (None, None))
    client = FakeEmptyWAFV2Client()
    distributor = ResultDistributor()
    wafv2_limits = WAFV2Limits(
        as_client(client), "region", config, "REGIONAL", distributor=distributor
    )
    wafv2_summary = WAFV2Summary(
        as_client(client), "region", config, "REGIONAL", distributor=distributor
    )
    distributor.add(wafv2_limits.name, wafv2_summary)

    wafv2_limits.run()
    wafv2_summary.run()

    assert client.web_acl_listings == 1


Wafv2Sections = Mapping[str, WAFV2Limits | WAFV2Summary | WAFV2WebACL]


def test_search_string_bytes_handling_in_get_wafv2_web_acls() -> None:
    fake_wafv2_client = as_client(FakeWAFV2Client())

    def get_response_content(
        response: Mapping[str, object], key: str, dflt: object = None
    ) -> object:
        if dflt is None:
            dflt = []
        if key in response:
            return response[key]
        return dflt

    res = _get_wafv2_web_acls(fake_wafv2_client, "us-east-1", get_response_content, None, None)
    search_string = res[0]["Rules"][0]["Statement"]["ByteMatchStatement"]["SearchString"]  # type: ignore[index]
    assert isinstance(search_string, str)

    for rule in res[0]["Rules"]:  # type: ignore[attr-defined]
        if "RateBasedStatement" in rule["Statement"]:
            search_string = rule["Statement"]["RateBasedStatement"]["ScopeDownStatement"][
                "ByteMatchStatement"
            ]["SearchString"]
            assert isinstance(search_string, str)
        if "NotStatement" in rule["Statement"]:
            search_string = rule["Statement"]["NotStatement"]["Statement"]["ByteMatchStatement"][
                "SearchString"
            ]
            assert isinstance(search_string, str)
        if "AndStatement" in rule["Statement"]:
            search_string = rule["Statement"]["AndStatement"]["Statements"][0][
                "ByteMatchStatement"
            ]["SearchString"]
            assert isinstance(search_string, str)


class FakeNestedStatementsWAFV2Client:
    def list_web_acls(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"WebACLs": [{"Name": "nested", "Id": "id"}]}

    def get_web_acl(
        self,
        Name: str | None = None,  # noqa: ARG002
        Scope: str | None = None,  # noqa: ARG002
        Id: str | None = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        return {
            "WebACL": {
                "Name": "nested",
                "Rules": [
                    {
                        "Statement": {
                            "NotStatement": {
                                "Statement": {"ByteMatchStatement": {"SearchString": b"not-nested"}}
                            }
                        }
                    },
                    {
                        "Statement": {
                            "OrStatement": {
                                "Statements": [
                                    {
                                        "NotStatement": {
                                            "Statement": {
                                                "ByteMatchStatement": {"SearchString": b"or-nested"}
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    },
                    {
                        "Statement": {
                            "ManagedRuleGroupStatement": {
                                "ScopeDownStatement": {
                                    "ByteMatchStatement": {"SearchString": b"scope-down"}
                                }
                            }
                        }
                    },
                ],
            }
        }


def test_nested_search_strings_can_be_written_as_json() -> None:
    def get_response_content(
        response: Mapping[str, object],
        key: str,
        dflt: object = None,  # noqa: ARG001
    ) -> object:
        return response[key]

    web_acls = _get_wafv2_web_acls(
        as_client(FakeNestedStatementsWAFV2Client()),
        "REGIONAL",
        get_response_content,
        None,
        None,
    )

    written = json.dumps(web_acls)
    assert [text in written for text in ("not-nested", "or-nested", "scope-down")] == [
        True,
        True,
        True,
    ]


class FakeBinarySearchStringWAFV2Client:
    def list_web_acls(self, Scope: str | None = None) -> Mapping[str, object]:  # noqa: ARG002
        return {"WebACLs": [{"Name": "binary", "Id": "id"}]}

    def get_web_acl(
        self,
        Name: str | None = None,  # noqa: ARG002
        Scope: str | None = None,  # noqa: ARG002
        Id: str | None = None,  # noqa: ARG002
    ) -> Mapping[str, object]:
        return {
            "WebACL": {
                "Name": "binary",
                "Rules": [{"Statement": {"ByteMatchStatement": {"SearchString": b"\xffbin"}}}],
            }
        }


def test_search_string_that_is_not_utf8_keeps_its_bytes_escaped() -> None:
    def get_response_content(
        response: Mapping[str, object],
        key: str,
        dflt: object = None,  # noqa: ARG001
    ) -> object:
        return response[key]

    web_acls = _get_wafv2_web_acls(
        as_client(FakeBinarySearchStringWAFV2Client()),
        "REGIONAL",
        get_response_content,
        None,
        None,
    )

    statement = web_acls[0]["Rules"][0]["Statement"]  # type: ignore[index]
    assert statement["ByteMatchStatement"]["SearchString"] == "\\xffbin"


def create_sections(
    names: object | None,
    tags: OverallTags,
    is_regional: bool,
    tag_import: TagsOption = TagsImportPatternOption.import_all,
) -> Wafv2Sections:
    region = "region" if is_regional else "us-east-1"
    scope: Literal["REGIONAL", "CLOUDFRONT"] = "REGIONAL" if is_regional else "CLOUDFRONT"

    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
        tag_import,
    ).for_account("123456789012")
    config.add_single_service_config("wafv2_names", names)
    config.add_service_tags("wafv2_tags", tags)

    fake_wafv2_client = as_client(FakeWAFV2Client())
    fake_cloudwatch_client = as_client(FakeCloudwatchClient())

    distributor = ResultDistributor()

    # TODO: FakeWAFV2Client shoud actually subclass WAFV2Client.
    wafv2_limits = WAFV2Limits(fake_wafv2_client, region, config, scope, distributor=distributor)
    wafv2_summary = WAFV2Summary(fake_wafv2_client, region, config, scope, distributor=distributor)
    wafv2_web_acl = WAFV2WebACL(fake_cloudwatch_client, region, config, is_regional)

    distributor.add(wafv2_limits.name, wafv2_summary)
    distributor.add(wafv2_summary.name, wafv2_web_acl)

    return {
        "wafv2_limits": wafv2_limits,
        "wafv2_summary": wafv2_summary,
        "wafv2_web_acl": wafv2_web_acl,
    }


CreateWafv2SectionsOut = tuple[Wafv2Sections, Wafv2Sections]


class CreateWafv2Sections(Protocol):
    def __call__(
        self,
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> CreateWafv2SectionsOut: ...


@pytest.fixture()
def get_wafv2_sections() -> CreateWafv2Sections:
    def _create_wafv2_sections(
        names: object | None,
        tags: OverallTags,
        tag_import: TagsOption = TagsImportPatternOption.import_all,
    ) -> CreateWafv2SectionsOut:
        return create_sections(names, tags, True, tag_import), create_sections(
            names, tags, False, tag_import
        )

    return _create_wafv2_sections


wafv2_params = [
    (
        None,
        (None, None),
        ["Name-0", "Name-1", "Name-2"],
    ),
    (
        None,
        (["FOO"], ["BAR"]),
        [],
    ),
    (
        None,
        (["Key-0"], ["Value-0"]),
        ["Name-0", "Name-1"],
    ),
    (
        None,
        (["Key-0", "Key-0"], ["Value-0", "Bar"]),
        ["Name-0", "Name-1"],
    ),
    (
        ["Name-0"],
        (None, None),
        ["Name-0"],
    ),
    (
        ["Name-0", "Foobar"],
        (None, None),
        ["Name-0"],
    ),
    (
        ["Name-0", "Name-1"],
        (None, None),
        ["Name-0", "Name-1"],
    ),
    (
        ["Name-0", "Name-2"],
        (["FOO"], ["BAR"]),
        ["Name-0", "Name-2"],
    ),
]


def test_agent_aws_wafv2_regional_cloudfront() -> None:
    config = AWSConfig(
        "hostname",
        Args(),
        ([], []),
        NamingConvention.ip_region_instance,
        NonEC2PiggybackTemplate.LONG,
    ).for_account("123456789012")

    client = as_client(FakeWAFV2Client())
    region = "region"
    wafv2_limits_regional = WAFV2Limits(client, region, config, "REGIONAL")
    assert wafv2_limits_regional._region_report == region  # noqa: SLF001

    wafv2_limits_regional = WAFV2Limits(client, "us-east-1", config, "CLOUDFRONT")
    assert wafv2_limits_regional._region_report == "CloudFront"  # noqa: SLF001

    with pytest.raises(AssertionError, match="only be set to 'CLOUDFRONT'"):
        WAFV2Limits(client, "region", config, "CLOUDFRONT")

    with pytest.raises(AssertionError, match="is_regional should only be set to False"):
        WAFV2WebACL(client, "region", config, False)

    assert len(WAFV2WebACL(client, "region", config, True)._static_metric_dimensions) == 2  # noqa: SLF001
    assert len(WAFV2WebACL(client, "us-east-1", config, False)._static_metric_dimensions) == 1  # noqa: SLF001


def _test_limits(wafv2_sections: Wafv2Sections) -> None:
    wafv2_limits = wafv2_sections["wafv2_limits"]
    wafv2_limits_results = wafv2_limits.run().results

    assert wafv2_limits.cache_interval == 300
    assert wafv2_limits.period == 600
    assert wafv2_limits.name == "wafv2_limits"

    for result in wafv2_limits_results:
        if result.piggyback_hostname == ACCOUNT_HOST:
            assert len(result.content) == 4
        else:
            assert len(result.content) == 1


@pytest.mark.parametrize("names,tags,found_instances", wafv2_params)
def test_agent_aws_wafv2_limits(
    get_wafv2_sections: CreateWafv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],  # noqa: ARG001
) -> None:
    for wafv2_sections in get_wafv2_sections(names, tags):
        _test_limits(wafv2_sections)


def _test_summary(
    wafv2_summary: WAFV2Limits | WAFV2Summary | WAFV2WebACL, found_instances: Sequence[str]
) -> None:
    wafv2_summary_results = wafv2_summary.run().results

    assert wafv2_summary.cache_interval == 300
    assert wafv2_summary.period == 600
    assert wafv2_summary.name == "wafv2_summary"

    if found_instances:
        assert len(wafv2_summary_results) == 1
        wafv2_summary_results = wafv2_summary_results[0]
        assert wafv2_summary_results.piggyback_hostname == ACCOUNT_HOST
        assert len(wafv2_summary_results.content) == len(found_instances)

    else:
        assert len(wafv2_summary_results) == 0


@pytest.mark.parametrize("names,tags,found_instances", wafv2_params)
def test_agent_aws_wafv2_summary_w_limits(
    get_wafv2_sections: CreateWafv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    for wafv2_sections in get_wafv2_sections(names, tags):
        _wafv2_limits_results = wafv2_sections["wafv2_limits"].run().results
        _test_summary(wafv2_sections["wafv2_summary"], found_instances)


@pytest.mark.parametrize("names,tags,found_instances", wafv2_params)
def test_agent_aws_wafv2_summary_wo_limits(
    get_wafv2_sections: CreateWafv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    for wafv2_sections in get_wafv2_sections(names, tags):
        _test_summary(wafv2_sections["wafv2_summary"], found_instances)


def _test_web_acl(wafv2_sections: Wafv2Sections, found_instances: Sequence[str]) -> None:
    _wafv2_summary_results = wafv2_sections["wafv2_summary"].run().results
    wafv2_web_acl = wafv2_sections["wafv2_web_acl"]
    wafv2_web_acl_results = wafv2_web_acl.run().results

    assert wafv2_web_acl.cache_interval == 300
    assert wafv2_web_acl.period == 600
    assert wafv2_web_acl.name == "wafv2_web_acl"
    assert len(wafv2_web_acl_results) == len(found_instances)

    for result in wafv2_web_acl_results:
        assert result.piggyback_hostname != ACCOUNT_HOST
        assert len(result.content) == 2


@pytest.mark.parametrize("names,tags,found_instances", wafv2_params)
def test_agent_aws_wafv2_web_acls_w_limits(
    get_wafv2_sections: CreateWafv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    for wafv2_sections in get_wafv2_sections(names, tags):
        _wafv2_limits_results = wafv2_sections["wafv2_limits"].run().results
        _test_web_acl(wafv2_sections, found_instances)


@pytest.mark.parametrize("names,tags,found_instances", wafv2_params)
def test_agent_aws_wafv2_web_acls_wo_limits(
    get_wafv2_sections: CreateWafv2Sections,
    names: Sequence[str] | None,
    tags: OverallTags,
    found_instances: Sequence[str],
) -> None:
    for wafv2_sections in get_wafv2_sections(names, tags):
        _test_web_acl(wafv2_sections, found_instances)


@pytest.mark.parametrize(
    "tag_import, expected_tags",
    [
        (
            TagsImportPatternOption.import_all,
            {
                "ARN-0": ["Key-0", "Key-1", "Key-2"],
                "ARN-1": ["Key-0", "Key-1", "Key-2"],
                "ARN-2": [],
            },
        ),
        (r".*-1$", {"ARN-0": ["Key-1"], "ARN-1": ["Key-1"], "ARN-2": []}),
        (
            TagsImportPatternOption.ignore_all,
            {"ARN-0": [], "ARN-1": [], "ARN-2": []},
        ),
    ],
)
def test_agent_aws_wafv2_summary_filters_tags(
    get_wafv2_sections: CreateWafv2Sections,
    tag_import: TagsOption,
    expected_tags: dict[str, Sequence[str]],
) -> None:
    for wafv2_sections in get_wafv2_sections(None, (None, None), tag_import):
        wafv2_sections["wafv2_limits"].run()
        wafv2_summary_results = wafv2_sections["wafv2_summary"].run().results
        wafv2_summary_result = wafv2_summary_results[0]

        for result in wafv2_summary_result.content:
            assert list(result["TagsForCmkLabels"].keys()) == expected_tags[result["ARN"]]


@pytest.mark.parametrize(
    "is_regional",
    [
        pytest.param(True, id="regional"),
        pytest.param(False, id="cloudfront"),
    ],
)
def test_agent_aws_wafv2_web_acl_metrics_go_to_a_host_per_web_acl(is_regional: bool) -> None:
    wafv2_sections = create_sections(None, (None, None), is_regional)
    wafv2_sections["wafv2_summary"].run()

    wafv2_web_acl_results = wafv2_sections["wafv2_web_acl"].run().results

    assert sorted(result.piggyback_hostname for result in wafv2_web_acl_results) == sorted(
        WEB_ACL_HOSTS.values()
    )


@pytest.mark.parametrize(
    ("is_regional", "expected_region"),
    [
        pytest.param(True, {"cmk/aws/region": "region"}, id="regional"),
        pytest.param(False, {}, id="global"),
    ],
)
def test_agent_aws_wafv2_web_acl_hosts_get_the_resource_labels(
    is_regional: bool, expected_region: Mapping[str, str]
) -> None:
    wafv2_sections = create_sections(None, (None, None), is_regional)
    wafv2_sections["wafv2_summary"].run()

    results = wafv2_sections["wafv2_web_acl"].run().results

    host = WEB_ACL_HOSTS["Name-2"]  # the third web ACL has no tags
    assert {result.piggyback_hostname: result.piggyback_host_labels for result in results}[
        host
    ] == {
        "cmk/aws/service": "wafv2",
        "cmk/aws/name": "Name-2",
        "cmk/aws/resource_id": "Id-2",
        "cmk/aws/arn": "ARN-2",
        **expected_region,
    }
