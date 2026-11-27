#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import Annotated, Literal

from pydantic import Discriminator

from cmk.gui.openapi.framework.model import api_field, api_model, ApiOmitted
from cmk.gui.type_defs import FilterName
from cmk.gui.views.drilldown_filters import DropReason

from .contextual_link import VisualLocation


@api_model
class ResolvedLink:
    title: str = api_field(description="The title of the target visual.")
    description: str | ApiOmitted = api_field(
        default_factory=ApiOmitted,
        description="How the target relates to the clicked element, if the link has a description.",
    )
    location: VisualLocation = api_field(description="The target visual.")
    include_context: bool = api_field(
        description="Whether the link carries the widget's effective filter context."
    )
    include_time_range: bool = api_field(
        description="Whether the link carries the dashboard's time range."
    )
    show_filter_form: bool = api_field(
        description="Whether the target opens with its filter form shown."
    )
    show_filters_and_time_range: bool = api_field(
        description=(
            "Whether the link menu shows the filters and the time range the link passes on, "
            "besides its target."
        )
    )


@api_model
class EncodedFilter:
    status: Literal["encoded"] = api_field(description="The filter travels with the link.")
    variables: dict[str, str] = api_field(
        description="The HTTP variables that carry the filter to the target."
    )
    missing_keys: list[str] | ApiOmitted = api_field(
        default_factory=ApiOmitted,
        description="The configured keys the clicked element lacks; the filter travels without them.",
    )


@api_model
class DroppedFilter:
    status: Literal["dropped"] = api_field(description="The filter does not travel with the link.")
    reason: DropReason = api_field(description="Why the filter does not travel.")
    missing_keys: list[str] | ApiOmitted = api_field(
        default_factory=ApiOmitted,
        description="The configured keys the clicked element lacks, for a filter that takes keys.",
    )


@api_model
class DeferredFilter:
    status: Literal["deferred"] = api_field(
        description="The filter takes the values of the clicked element's objects on click."
    )


type FilterResult = Annotated[
    EncodedFilter | DroppedFilter | DeferredFilter, Discriminator("status")
]


@api_model
class LinkProperties:
    links: list[dict[FilterName, FilterResult]] = api_field(
        description="One map of filter results per resolved link, in the order of the links."
    )
