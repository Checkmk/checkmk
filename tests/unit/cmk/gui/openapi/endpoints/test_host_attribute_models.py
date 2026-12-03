#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import json

import pytest
from pydantic import TypeAdapter, ValidationError

from cmk.ccc.hostaddress import HostName
from cmk.ccc.version import Edition
from cmk.gui.config import Config
from cmk.gui.logged_in import LoggedInNobody
from cmk.gui.openapi.api_endpoints.models.host_attribute_models import (
    BaseHostAttributeModel,
    HostAttributeRequestModel,
    HostAttributeResponseModel,
    HostConfigAttributeRequestModel,
)
from cmk.gui.openapi.framework.model import json_dump_without_omitted
from cmk.licensing.basics.options import OptionName
from tests.testlib.unit.gui.validation_context import make_validation_context


def test_parents_validator(sample_host: str) -> None:
    result = TypeAdapter(  # astrein: disable=pydantic-type-adapter
        BaseHostAttributeModel
    ).validate_python(
        {"parents": [sample_host]}, context=make_validation_context(Config(), LoggedInNobody())
    )
    assert result.parents == [HostName(sample_host)]


@pytest.mark.parametrize(
    "kind, direction, error",
    [
        pytest.param("later", "parent", "Unknown relation kind 'later'", id="unknown kind"),
        pytest.param(
            "management",
            "symmetric",
            "The relation kind 'management' has no direction 'symmetric'",
            id="known kind, wrong direction",
        ),
    ],
)
def test_a_relation_this_version_cannot_place_is_refused_with_its_reason(
    kind: str, direction: str, error: str
) -> None:
    with pytest.raises(ValidationError, match=error):
        TypeAdapter(  # astrein: disable=pydantic-type-adapter
            HostConfigAttributeRequestModel
        ).validate_python({"relations": [{"kind": kind, "direction": direction, "host": "os1"}]})


def test_bake_agent_package_allowed_when_bakery_feature_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.framework.model.restrict_features.is_option_enabled",
        lambda _omd_root, option: option is OptionName.BAKERY,
    )

    result = TypeAdapter(  # astrein: disable=pydantic-type-adapter
        BaseHostAttributeModel
    ).validate_python({"bake_agent_package": True})

    assert result.bake_agent_package is True


def test_bake_agent_package_rejected_when_bakery_feature_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.framework.model.restrict_features.is_option_enabled",
        lambda _omd_root, _option: False,
    )

    with pytest.raises(
        ValidationError, match="bake_agent_package field is not supported by this license"
    ):
        TypeAdapter(  # astrein: disable=pydantic-type-adapter
            BaseHostAttributeModel
        ).validate_python({"bake_agent_package": True})


_POD_A_FILTER = {
    "type": "and",
    "conjuncts": [
        {"type": "equals", "key": {"kind": "resource", "name": "k8s.pod.name"}, "value": "pod-a"}
    ],
}


def _enable_ultimate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.framework.model.restrict_editions.edition",
        lambda _omd_root: Edition.ULTIMATE,
    )


def test_metrics_association_request_is_stored_as_one_attribute_filter_per_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_ultimate(monkeypatch)
    payload = {
        "metrics_association": [
            "enabled",
            {
                "host_name_lookup_rules": [
                    {"attribute_filter": _POD_A_FILTER},
                    {"attribute_filter": {"type": "and", "conjuncts": []}},
                ],
            },
        ]
    }

    model = TypeAdapter(  # astrein: disable=pydantic-type-adapter
        HostAttributeRequestModel
    ).validate_python(payload)

    assert model.to_internal()["metrics_association"] == (
        "enabled",
        {
            "host_name_lookup_rules": [
                {"attribute_filter": _POD_A_FILTER},
                {"attribute_filter": {"type": "and", "conjuncts": []}},
            ],
        },
    )


def test_metrics_association_attribute_filter_reads_back_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer that diffs what it sent against what it reads back (DCD) sees no change.
    Regression test for CMK-38656 (every DCD cycle reported every host as modified)."""
    _enable_ultimate(monkeypatch)
    sent_rule = {
        "attribute_filter": {
            "type": "or",
            "disjuncts": [
                {
                    "type": "and",
                    "conjuncts": [
                        {
                            "type": "contains",
                            "key": {"kind": "resource", "name": "service.name"},
                            "value": "shop",
                        },
                        {
                            "type": "not",
                            "condition": {
                                "type": "exists",
                                "key": {"kind": "scope", "name": "otel.scope.name"},
                            },
                        },
                    ],
                },
                {
                    "type": "regex",
                    "key": {"kind": "data_point", "name": "unit"},
                    "value": "^by.*s$",
                },
            ],
        }
    }
    request = TypeAdapter(  # astrein: disable=pydantic-type-adapter
        HostAttributeRequestModel
    ).validate_python({"metrics_association": ["enabled", {"host_name_lookup_rules": [sent_rule]}]})

    response = HostAttributeResponseModel.from_internal(request.to_internal(), set())

    read_back = json.loads(json_dump_without_omitted(HostAttributeResponseModel, response))
    assert read_back["metrics_association"] == [
        "enabled",
        {"host_name_lookup_rules": [sent_rule]},
    ]


def test_metrics_association_attribute_filter_the_editor_cannot_show_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_ultimate(monkeypatch)
    payload = {
        "metrics_association": [
            "enabled",
            {
                "host_name_lookup_rules": [
                    {
                        "attribute_filter": {
                            "type": "and",
                            "conjuncts": [
                                {"type": "or", "disjuncts": [_POD_A_FILTER["conjuncts"][0]]},
                            ],
                        }
                    },
                ],
            },
        ]
    }

    with pytest.raises(ValidationError, match="OR of ANDs"):
        TypeAdapter(  # astrein: disable=pydantic-type-adapter
            HostAttributeRequestModel
        ).validate_python(payload)


def test_metrics_association_empty_lookup_rules_request_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An enabled association always names at least one host name lookup rule, so an empty list
    is rejected."""
    _enable_ultimate(monkeypatch)
    payload = {
        "metrics_association": [
            "enabled",
            {
                "host_name_lookup_rules": [],
            },
        ]
    }

    with pytest.raises(ValidationError):
        TypeAdapter(  # astrein: disable=pydantic-type-adapter
            HostAttributeRequestModel
        ).validate_python(payload)
