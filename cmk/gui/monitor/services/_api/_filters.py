#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from collections.abc import Mapping
from typing import Annotated, Final, Literal

from annotated_types import MinLen
from pydantic import AfterValidator, PlainValidator, StringConstraints, TypeAdapter

from cmk.ccc.site import SiteId
from cmk.gui.config import active_config
from cmk.gui.monitor.shared import FilterNode as HostFilterNode
from cmk.gui.monitor.shared import livestatus_filter_lines, validate_host_columns_only
from cmk.gui.monitor.site_scope import SiteScopedFilter, SiteScopeExtractor
from cmk.gui.openapi.framework.model import api_field, api_model
from cmk.gui.utils.labels import encode_label_for_livestatus, Label
from cmk.livestatus_client import lqencode, quote_dict
from cmk.livestatus_client.expressions import LqSafe

from .._models import (
    CRASH_MARKER,
    HostState,
    HostStateLabel,
    ServiceFilter,
    ServiceState,
    ServiceStateLabel,
)
from ._validators import validate_label_pairs, validate_uniqueness, validate_unix_timestamp

# NOTE: these models are named with a "Service" prefix (unlike their hosts counterparts) because
# the OpenAPI spec registers component schemas by class name across every endpoint family; an
# unprefixed name would collide with the identically-shaped, but differently-fielded, hosts filter
# models.

_NO_NEWLINES_REGEX = r"^[^\n]*$"

_LABEL_SEPARATOR = ":"

_WILDCARD = "*"

# Ends a value that itself ends in "*": "key:val\*" is the value "val*".
_LITERAL_WILDCARD = "\\*"

# The names of a dict column live in a list column of their own, which is what a
# key with no value has to be matched against.
_LABEL_NAME_COLUMNS = {"labels": "label_names", "tags": "tag_names"}

type ServiceStringOp = Literal["contains", "matches"]

type ServiceLabelField = Literal["labels", "tags"]

type ServiceNameListField = Literal["contacts", "contact_groups", "groups"]

type ServiceTimestampOp = Literal["lt", "lte", "gt", "gte"]


@api_model
class ServiceStringCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal["name", "host_name", "summary", "contacts"] = api_field(
        description="String service field to filter on", example="name"
    )
    op: ServiceStringOp = api_field(description="String match operation", example="contains")
    value: str = api_field(
        description="Value to match against the field", example="CPU", pattern=_NO_NEWLINES_REGEX
    )


@api_model
class ServiceStateChoiceCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal["state"] = api_field(description="Service state field", example="state")
    op: Literal["one_of"] = api_field(description="Set membership operation", example="one_of")
    value: Annotated[list[ServiceStateLabel], MinLen(1), AfterValidator(validate_uniqueness)] = (
        api_field(
            description="Service states to match",
            example=["OK", "WARN"],
        )
    )


@api_model
class ServiceHostStateChoiceCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal["host_state"] = api_field(
        description="State of the host the service runs on", example="host_state"
    )
    op: Literal["one_of"] = api_field(description="Set membership operation", example="one_of")
    value: Annotated[list[HostStateLabel], MinLen(1), AfterValidator(validate_uniqueness)] = (
        api_field(
            description="Host states to match",
            example=["DOWN", "UNREACHABLE"],
        )
    )


@api_model
class ServiceSiteChoiceCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal["site_id"] = api_field(description="Site field", example="site_id")
    op: Literal["one_of"] = api_field(description="Set membership operation", example="one_of")
    value: Annotated[
        list[SiteId],
        MinLen(1),
        AfterValidator(validate_uniqueness),
    ] = api_field(description="Site IDs to match", example=["local"])


@api_model
class ServiceBooleanCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal[
        "acknowledged",
        "in_downtime",
        "host_in_downtime",
        "notifications_enabled",
        "has_comments",
        "active_checks_disabled",
        "passive_checks_disabled",
        "in_notification_period",
        "in_service_period",
        "in_check_period",
        "check_crashed",
        "is_flapping",
        "stale",
    ] = api_field(
        description="Boolean field of the service or its host to filter on", example="acknowledged"
    )
    op: Literal["eq"] = api_field(description="Equality operation", example="eq")
    value: bool = api_field(description="Boolean value to compare against", example=False)


@api_model
class ServiceTimestampCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: Literal["last_check", "last_state_change"] = api_field(
        description="Timestamp service field to filter on", example="last_check"
    )
    op: ServiceTimestampOp = api_field(description="Timestamp comparison operation", example="gte")
    value: Annotated[
        int, PlainValidator(func=validate_unix_timestamp, json_schema_input_type=int)
    ] = api_field(
        description=(
            "Unix timestamp to compare against, in whole seconds since the epoch (UTC). "
            "Formatted timestamps such as ISO-8601 strings are not accepted."
        ),
        example=1752405510,
    )


@api_model
class ServiceLabelChoiceCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: ServiceLabelField = api_field(
        description="Key/value service field to filter on", example="labels"
    )
    op: Literal["one_of", "all_of"] = api_field(
        description="Set membership operation", example="all_of"
    )
    value: Annotated[
        list[Annotated[str, StringConstraints(pattern=_NO_NEWLINES_REGEX)]],
        MinLen(1),
        AfterValidator(validate_uniqueness),
        AfterValidator(validate_label_pairs),
    ] = api_field(
        description=(
            "Pairs to match, each written as 'key:value'. With 'all_of' a service matches only "
            "when it carries every pair, with 'one_of' when it carries any one of them. The "
            "first colon separates the two halves, so a value may contain colons. A trailing "
            "'*' matches by prefix: 'key:va*' takes every value of that key starting with "
            "'va', 'key:*' any value of exactly that key, 'ke*' every key starting with 'ke', "
            "whatever its value. "
            "An empty value matches the empty value: 'key:'. A value that itself ends in "
            "'*' is written with a backslash before it: 'key:va\\*' takes only the value "
            "'va*'."
        ),
        example=["cmk/os_family:linux"],
    )


@api_model
class ServiceNameChoiceCondition:
    type: Literal["condition"] = api_field(
        description="Node type discriminator", example="condition"
    )
    field: ServiceNameListField = api_field(
        description="List-valued service field to filter on", example="contact_groups"
    )
    op: Literal["one_of", "all_of"] = api_field(
        description="Set membership operation", example="one_of"
    )
    value: Annotated[
        list[Annotated[str, StringConstraints(pattern=_NO_NEWLINES_REGEX)]],
        MinLen(1),
        AfterValidator(validate_uniqueness),
    ] = api_field(
        description=(
            "Names to match. With 'one_of' a service matches when the field holds any one of "
            "them, with 'all_of' only when it holds every one. A trailing '*' matches by prefix."
        ),
        example=["all"],
    )


type ServiceConditionNode = (
    ServiceStateChoiceCondition
    | ServiceHostStateChoiceCondition
    | ServiceStringCondition
    | ServiceSiteChoiceCondition
    | ServiceBooleanCondition
    | ServiceTimestampCondition
    | ServiceLabelChoiceCondition
    | ServiceNameChoiceCondition
)


@api_model(slots=False)
class ServiceAndNode:
    type: Literal["and"] = api_field(
        description="Logical AND: all children must match", example="and"
    )
    children: Annotated[list[ServiceFilterNode], MinLen(2)] = api_field(
        description="Child filter nodes",
        example=[
            ServiceStringCondition(type="condition", field="name", op="contains", value="CPU"),
            ServiceStateChoiceCondition(type="condition", field="state", op="one_of", value=["OK"]),
        ],
    )


@api_model(slots=False)
class ServiceOrNode:
    type: Literal["or"] = api_field(
        description="Logical OR: at least one child must match", example="or"
    )
    children: Annotated[list[ServiceFilterNode], MinLen(2)] = api_field(
        description="Child filter nodes",
        example=[
            ServiceStringCondition(type="condition", field="name", op="contains", value="CPU"),
            ServiceStateChoiceCondition(type="condition", field="state", op="one_of", value=["OK"]),
        ],
    )


@api_model(slots=False)
class ServiceNotNode:
    type: Literal["not"] = api_field(
        description="Logical NOT: the child must not match", example="not"
    )
    child: ServiceFilterNode = api_field(description="Child filter node")


@api_model(slots=False)
class ServiceHostNode:
    type: Literal["host"] = api_field(
        description="Host scope: the host of the service must match the child", example="host"
    )
    child: Annotated[HostFilterNode, AfterValidator(validate_host_columns_only)] = api_field(
        description=(
            "Filter node on the host of the service, as the hosts listing takes it, except for "
            "'site_id' and 'folder' conditions"
        ),
        example={"type": "condition", "field": "labels", "op": "all_of", "value": ["env:prod"]},
    )


type ServiceFilterNode = (
    ServiceAndNode | ServiceOrNode | ServiceNotNode | ServiceHostNode | ServiceConditionNode
)

SERVICE_FILTER_NODE: Final = TypeAdapter[ServiceFilterNode](ServiceFilterNode)


_SITE_SCOPE: SiteScopeExtractor[ServiceFilterNode] = SiteScopeExtractor(
    site_condition=ServiceSiteChoiceCondition,
    and_node=ServiceAndNode,
    or_node=ServiceOrNode,
    not_node=ServiceNotNode,
    make_and=lambda children: ServiceAndNode(type="and", children=children),
)


def scope_filter_by_site(node: ServiceFilterNode) -> SiteScopedFilter[ServiceFilterNode]:
    """Split off the tree's 'site_id' condition, see `SiteScopeExtractor`."""
    return _SITE_SCOPE.scope(node)


def parse_as_livestatus_filter(node: ServiceFilterNode) -> ServiceFilter:
    filters: list[str] = []
    _accumulate_filters(node, filters)
    return ServiceFilter("\n".join(str(LqSafe(f)) for f in filters))


def _anchored(prefix: str) -> str:
    return f"^{re.escape(prefix)}"


def _label_choice_filters(field: str, pairs: list[str]) -> list[str]:
    lines: list[str] = []
    for pair in pairs:
        key, separator, value = pair.partition(_LABEL_SEPARATOR)
        if not separator:
            column = _LABEL_NAME_COLUMNS[field]
            lines.append(f"Filter: {column} ~ {lqencode(_anchored(key.removesuffix(_WILDCARD)))}")
        elif value.endswith(_LITERAL_WILDCARD):
            literal = value.removesuffix(_LITERAL_WILDCARD) + _WILDCARD
            lines.append(encode_label_for_livestatus(field, Label(key, literal, False)))
        elif value == _WILDCARD:
            lines.append(f"Filter: {_LABEL_NAME_COLUMNS[field]} >= {lqencode(key)}")
        elif value.endswith(_WILDCARD):
            lines.append(
                f"Filter: {lqencode(field)} ~ {lqencode(quote_dict(key))} "
                f"{lqencode(quote_dict(_anchored(value.removesuffix(_WILDCARD))))}"
            )
        else:
            lines.append(encode_label_for_livestatus(field, Label(key, value, False)))
    return lines


def _name_choice_filters(field: str, names: list[str]) -> list[str]:
    return [
        (
            f"Filter: {field} ~ {lqencode(_anchored(name.removesuffix(_WILDCARD)))}"
            if name.endswith(_WILDCARD)
            else f"Filter: {field} >= {lqencode(name)}"
        )
        for name in names
    ]


def _manually_disabled_filters(attribute: str, *, column: str | None = None) -> list[str]:
    """Match objects whose ``attribute`` a user switched off, not ones that never had it on.

    Mirrors the repository's own derivation: the setting being 0 is not enough, the attribute
    also has to appear in the modified-attributes list. Pass ``column`` where the setting's own
    column is named differently from the modified attribute.
    """
    return [
        f"Filter: modified_attributes_list >= {attribute}",
        f"Filter: {column or attribute} = 0",
        "And: 2",
    ]


def _accumulate_filters(node: ServiceFilterNode, filters: list[str]) -> None:
    match node:
        case ServiceStringCondition():
            column = _LIVESTATUS_FIELD_OVERRIDES.get(node.field, node.field)
            filters.append(f"Filter: {column} {_STRING_OP_TO_LS[node.op]} {node.value}")

        case ServiceStateChoiceCondition():
            clauses = [_state_choice_clause(node.field, value) for value in node.value]
            for clause in clauses:
                filters.extend(clause)

            match node.op:
                case "one_of" if len(clauses) > 1:
                    filters.append(f"Or: {len(clauses)}")

        case ServiceHostStateChoiceCondition():
            host_clauses = [_host_state_choice_clause(value) for value in node.value]
            for clause in host_clauses:
                filters.extend(clause)

            if len(host_clauses) > 1:
                filters.append(f"Or: {len(host_clauses)}")

        case ServiceTimestampCondition():
            filters.append(f"Filter: {node.field} {_TIMESTAMP_OP_TO_LS[node.op]} {node.value}")

        case ServiceBooleanCondition():
            match node.field:
                case "in_downtime":
                    # Livestatus has no boolean downtime column; a service is in a scheduled
                    # downtime when scheduled_downtime_depth is greater than zero.
                    op = ">" if node.value else "="
                    filters.append(f"Filter: scheduled_downtime_depth {op} 0")
                case "host_in_downtime":
                    op = ">" if node.value else "="
                    filters.append(f"Filter: host_scheduled_downtime_depth {op} 0")
                case "has_comments":
                    # Livestatus has no comment count; the comment id list is filterable for
                    # emptiness alone, which is exactly the question the icon answers.
                    op = "!=" if node.value else "="
                    filters.append(f"Filter: comments {op}")
                case "active_checks_disabled":
                    filters.extend(_manually_disabled_filters("active_checks_enabled"))
                    if not node.value:
                        filters.append("Negate:")
                case "passive_checks_disabled":
                    filters.extend(
                        _manually_disabled_filters(
                            "passive_checks_enabled", column="accept_passive_checks"
                        )
                    )
                    if not node.value:
                        filters.append("Negate:")
                case "in_check_period":
                    # A service has one period per check kind and is checked only inside both,
                    # which is what the icon reports, so the filter has to ask for both too.
                    filters.extend(
                        [
                            "Filter: in_check_period = 1",
                            "Filter: in_passive_check_period = 1",
                            "And: 2",
                        ]
                    )
                    if not node.value:
                        filters.append("Negate:")
                case "check_crashed":
                    # Livestatus knows nothing of crashes; a crashed check is an UNKNOWN result
                    # carrying the marker cmk.base appends, which is what the icon reads too.
                    filters.extend(
                        [
                            f"Filter: state = {ServiceState.UNKNOWN}",
                            f"Filter: plugin_output ~ {lqencode(CRASH_MARKER)}",
                            "And: 2",
                        ]
                    )
                    if not node.value:
                        filters.append("Negate:")
                case "stale":
                    # Livestatus has no boolean stale column; a service is stale when its
                    # staleness exceeds the configured threshold.
                    op = ">=" if node.value else "<"
                    filters.append(f"Filter: staleness {op} {active_config.staleness_threshold}")
                case _:
                    filters.append(f"Filter: {node.field} = {int(node.value)}")

        case ServiceLabelChoiceCondition():
            filters.extend(_label_choice_filters(node.field, node.value))

            match node.op:
                case "one_of" if len(node.value) > 1:
                    filters.append(f"Or: {len(node.value)}")
                case "all_of" if len(node.value) > 1:
                    filters.append(f"And: {len(node.value)}")

        case ServiceNameChoiceCondition():
            filters.extend(_name_choice_filters(node.field, node.value))

            match node.op:
                case "one_of" if len(node.value) > 1:
                    filters.append(f"Or: {len(node.value)}")
                case "all_of" if len(node.value) > 1:
                    filters.append(f"And: {len(node.value)}")

        case ServiceSiteChoiceCondition():
            raise AssertionError("Site conditions are not fully supported as filter nodes.")

        case ServiceAndNode() | ServiceOrNode():
            for child in node.children:
                _accumulate_filters(child, filters)

            match node.type:
                case "and":
                    filters.append(f"And: {len(node.children)}")
                case "or":
                    filters.append(f"Or: {len(node.children)}")

        case ServiceNotNode():
            _accumulate_filters(node.child, filters)
            filters.append("Negate:")

        case ServiceHostNode():
            # The services table carries every column of the host, named with a "host_" prefix.
            filters.extend(livestatus_filter_lines(node.child, column_prefix="host_"))


def _state_choice_clause(field: str, value: ServiceStateLabel) -> list[str]:
    """A pending service's raw ``state`` column is meaningless (always 0, coinciding with OK), so
    'PENDING' is matched on ``has_been_checked`` instead, and every other state excludes pending
    services the same way rather than silently bucketing them in with a real state."""
    if value == "PENDING":
        return ["Filter: has_been_checked = 0"]
    return [
        f"Filter: {field} = {ServiceState[value]}",
        "Filter: has_been_checked = 1",
        "And: 2",
    ]


def _host_state_choice_clause(value: HostStateLabel) -> list[str]:
    if value == "PENDING":
        return ["Filter: host_has_been_checked = 0"]
    return [
        f"Filter: host_state = {HostState[value]}",
        "Filter: host_has_been_checked = 1",
        "And: 2",
    ]


_STRING_OP_TO_LS = {
    "contains": "~~",
    "matches": "~",
}
_TIMESTAMP_OP_TO_LS = {
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
}
# The domain names these fields after what the table shows, which for some of them differs from
# the livestatus column they are read from.
_LIVESTATUS_FIELD_OVERRIDES: Mapping[str, str] = {
    "name": "description",
    "summary": "plugin_output",
}
