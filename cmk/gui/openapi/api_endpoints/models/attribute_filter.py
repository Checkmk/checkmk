#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The attribute-filter wire format as REST API models. Mirrors ``attribute_filter.json``."""

from collections.abc import Sequence
from typing import Annotated, assert_never, Literal, Self

from annotated_types import MinLen
from pydantic import AfterValidator, Discriminator

from cmk.gui.openapi.framework.model import api_field, api_model
from cmk.gui.openapi.framework.model.common_fields import NonBlankStr
from cmk.shared_typing import attribute_filter as wire


@api_model
class AttributeFilterKey:
    kind: Literal["scope", "resource", "data_point"] = api_field(
        description="Which of the OpenTelemetry attribute sets the key belongs to.",
        example="resource",
    )
    name: NonBlankStr = api_field(description="The attribute name.", example="service.name")

    def to_internal(self) -> wire.AttributeKey:
        return wire.AttributeKey(kind=self.kind, name=self.name)

    @classmethod
    def from_internal(cls, key: wire.AttributeKey) -> Self:
        return cls(kind=key.kind, name=key.name)


@api_model
class _AttributeFilterLeaf:
    """A condition on a single attribute - the only thing a negation may wrap."""


@api_model
class _AttributeConditionBase(_AttributeFilterLeaf):
    key: AttributeFilterKey = api_field(description="The attribute to match.")
    # The editor drops a value-less condition, so accepting one would silently lose it on the
    # next save.
    value: Annotated[str, MinLen(1)] = api_field(
        description="The value to match against.", example="frontend"
    )


@api_model
class AttributeFilterEquals(_AttributeConditionBase):
    type: Literal["equals"] = api_field(description="The attribute equals the value.")

    def to_internal(self) -> wire.AttributeFilterEquals:
        return wire.AttributeFilterEquals(
            type="equals", key=self.key.to_internal(), value=self.value
        )


@api_model
class AttributeFilterContains(_AttributeConditionBase):
    type: Literal["contains"] = api_field(description="The attribute contains the value.")

    def to_internal(self) -> wire.AttributeFilterContains:
        return wire.AttributeFilterContains(
            type="contains", key=self.key.to_internal(), value=self.value
        )


@api_model
class AttributeFilterStartsWith(_AttributeConditionBase):
    type: Literal["starts_with"] = api_field(description="The attribute starts with the value.")

    def to_internal(self) -> wire.AttributeFilterStartsWith:
        return wire.AttributeFilterStartsWith(
            type="starts_with", key=self.key.to_internal(), value=self.value
        )


@api_model
class AttributeFilterEndsWith(_AttributeConditionBase):
    type: Literal["ends_with"] = api_field(description="The attribute ends with the value.")

    def to_internal(self) -> wire.AttributeFilterEndsWith:
        return wire.AttributeFilterEndsWith(
            type="ends_with", key=self.key.to_internal(), value=self.value
        )


@api_model
class AttributeFilterRegex(_AttributeConditionBase):
    type: Literal["regex"] = api_field(description="The attribute matches the value as a regex.")

    def to_internal(self) -> wire.AttributeFilterRegex:
        return wire.AttributeFilterRegex(type="regex", key=self.key.to_internal(), value=self.value)


@api_model
class AttributeFilterExists(_AttributeFilterLeaf):
    type: Literal["exists"] = api_field(description="The attribute is set, whatever its value.")
    key: AttributeFilterKey = api_field(description="The attribute that must be set.")

    def to_internal(self) -> wire.AttributeFilterExists:
        return wire.AttributeFilterExists(type="exists", key=self.key.to_internal())


@api_model
class AttributeFilterNot:
    type: Literal["not"] = api_field(description="Negates a single condition.")
    condition: AttributeFilter = api_field(description="The negated condition.")

    def to_internal(self) -> wire.AttributeFilterNot:
        return wire.AttributeFilterNot(type="not", condition=self.condition.to_internal())


@api_model
class AttributeFilterAnd:
    type: Literal["and"] = api_field(
        description="All conjuncts must match; an empty list matches everything."
    )
    conjuncts: Sequence[AttributeFilter] = api_field(
        description="The conditions that must all match."
    )

    def to_internal(self) -> wire.AttributeFilterAnd:
        return wire.AttributeFilterAnd(
            type="and", conjuncts=[conjunct.to_internal() for conjunct in self.conjuncts]
        )


@api_model
class AttributeFilterOr:
    type: Literal["or"] = api_field(description="At least one disjunct must match.")
    # An empty list would match nothing, which the editor cannot express: it reads such a filter
    # as "no conditions" and would save it back as the match-everything empty AND.
    disjuncts: Annotated[Sequence[AttributeFilter], MinLen(1)] = api_field(
        description="The alternatives, at least one of which must match."
    )

    def to_internal(self) -> wire.AttributeFilterOr:
        return wire.AttributeFilterOr(
            type="or", disjuncts=[disjunct.to_internal() for disjunct in self.disjuncts]
        )


AttributeFilter = Annotated[
    AttributeFilterEquals
    | AttributeFilterContains
    | AttributeFilterStartsWith
    | AttributeFilterEndsWith
    | AttributeFilterRegex
    | AttributeFilterExists
    | AttributeFilterNot
    | AttributeFilterAnd
    | AttributeFilterOr,
    Discriminator("type"),
]


def _is_literal(node: AttributeFilter) -> bool:
    return isinstance(node, _AttributeFilterLeaf) or (
        isinstance(node, AttributeFilterNot) and isinstance(node.condition, _AttributeFilterLeaf)
    )


def _is_disjunct(node: AttributeFilter) -> bool:
    return _is_literal(node) or (
        isinstance(node, AttributeFilterAnd)
        and all(_is_literal(conjunct) for conjunct in node.conjuncts)
    )


def validate_editor_normal_form(filter_: AttributeFilter) -> AttributeFilter:
    """Reject the nesting the designer's pill editor has no representation for."""
    disjuncts = filter_.disjuncts if isinstance(filter_, AttributeFilterOr) else (filter_,)
    if not all(_is_disjunct(disjunct) for disjunct in disjuncts):
        raise ValueError("must be an OR of ANDs of optionally negated conditions")
    return filter_


type EditorAttributeFilter = Annotated[AttributeFilter, AfterValidator(validate_editor_normal_form)]


def attribute_filter_from_internal(filter_: wire.AttributeFilter) -> AttributeFilter:
    """Convert the stored wire format into the API model."""
    match filter_:
        case wire.AttributeFilterEquals(key=key, value=value):
            return AttributeFilterEquals(
                type="equals", key=AttributeFilterKey.from_internal(key), value=value
            )
        case wire.AttributeFilterContains(key=key, value=value):
            return AttributeFilterContains(
                type="contains", key=AttributeFilterKey.from_internal(key), value=value
            )
        case wire.AttributeFilterStartsWith(key=key, value=value):
            return AttributeFilterStartsWith(
                type="starts_with", key=AttributeFilterKey.from_internal(key), value=value
            )
        case wire.AttributeFilterEndsWith(key=key, value=value):
            return AttributeFilterEndsWith(
                type="ends_with", key=AttributeFilterKey.from_internal(key), value=value
            )
        case wire.AttributeFilterRegex(key=key, value=value):
            return AttributeFilterRegex(
                type="regex", key=AttributeFilterKey.from_internal(key), value=value
            )
        case wire.AttributeFilterExists(key=key):
            return AttributeFilterExists(type="exists", key=AttributeFilterKey.from_internal(key))
        case wire.AttributeFilterNot(condition=condition):
            return AttributeFilterNot(
                type="not", condition=attribute_filter_from_internal(condition)
            )
        case wire.AttributeFilterAnd(conjuncts=conjuncts):
            return AttributeFilterAnd(
                type="and",
                conjuncts=[attribute_filter_from_internal(conjunct) for conjunct in conjuncts],
            )
        case wire.AttributeFilterOr(disjuncts=disjuncts):
            return AttributeFilterOr(
                type="or",
                disjuncts=[attribute_filter_from_internal(disjunct) for disjunct in disjuncts],
            )
    assert_never(filter_)
