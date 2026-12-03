#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Translate the filter context of the legacy visuals into the filter tree of a monitoring page.

A filter context is a ``VisualContext`` as the legacy views and the dashboards keep it. Each page
maps the legacy filters of the catalog it can express to the page field they target. The legacy
filters produce the pages' wire format, which the page then validates with its own filter model,
together with what was translated before: a field, an operator or a combination the page does not
accept is reported like any other filter without an equivalent.

A filter that is set but cannot be applied is reported instead of dropped, so that a caller never
shows more objects than the user asked for without knowing it.
"""

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass

from pydantic import TypeAdapter

from cmk.gui.type_defs import FilterHTTPVariables, FilterName, VisualContext

from ._catalog import legacy_filters, SITE_FILTERS
from ._filters import (
    all_of,
    FilterJSON,
    has_any_value,
    LegacyFilter,
    MultiFieldFilter,
    PageField,
    StateChoice,
    UntranslatableFilterError,
)


@dataclass(frozen=True)
class ContextFilterTranslation[F]:
    filter: F | None
    unapplied: Sequence[FilterName]


@dataclass(frozen=True)
class NestedField[T: str, F: PageField]:
    """A field of a node that scopes the condition to a related object, e.g. the host of a
    service: the condition on ``field`` becomes the child of a node of ``node_type``. A page types
    both with its own literals, e.g. ``NestedField[Literal["host"], HostField]``, so that a node
    type or field it does not have is a type error."""

    node_type: T
    field: F

    def wrap(self, node: FilterJSON) -> FilterJSON:
        return {"type": self.node_type, "child": node}


def _accept_any_tree(_node: FilterJSON) -> bool:
    return True


@dataclass(frozen=True)
class PageFilterModel[N, F]:
    """The filter model of a page: the tree it accepts, and ``check``, which turns the tree into
    the filter the page queries with and raises a ``ValueError`` for a tree the page cannot use,
    e.g. one with more than one site condition. ``accepts_shape`` rejects a tree by its structure
    before it is validated, e.g. one with conditions the page has nowhere to show."""

    tree: TypeAdapter[N]
    check: Callable[[N], F]
    accepts_shape: Callable[[FilterJSON], bool] = _accept_any_tree

    def validate(self, node: FilterJSON) -> F:
        if not self.accepts_shape(node):
            raise UntranslatableFilterError
        try:
            return self.check(self.tree.validate_python(node))
        # A pydantic ValidationError is a ValueError, too.
        except ValueError as exc:
            raise UntranslatableFilterError from exc


def check_and_keep_tree[N](check: Callable[[N], object]) -> Callable[[N], N]:
    """Wrap ``check`` so that it only validates the tree and returns it unchanged.

    Use it as ``PageFilterModel.check`` for links: a link carries the whole tree, including its
    site condition, and the page checks it again when it opens."""

    def check_and_return(node: N) -> N:
        check(node)
        return node

    return check_and_return


def translate_context[N, F](
    context: VisualContext,
    fields: Mapping[FilterName, PageField | NestedField[str, PageField]],
    page: PageFilterModel[N, F],
    *,
    tag_groups: Set[str] = frozenset(),
) -> ContextFilterTranslation[F]:
    """Translate the legacy filters in ``fields`` to conditions on the page field each is mapped
    to, wrapped in the node of a ``NestedField``, in the order of ``fields``: where the page cannot
    take two filters together, the one listed first is applied. A filter that spans several fields
    is mapped to the field of each of its roles. Raises a ``ValueError`` for a filter missing from
    the catalog, or mapped to fields that do not fit it. ``tag_groups`` are the IDs of the
    configured tag groups, which the filter for tags needs."""
    catalog = legacy_filters(tag_groups=tag_groups)
    if unknown := fields.keys() - catalog.keys():
        raise ValueError(f"Not in the catalog of legacy filters: {sorted(unknown)}")
    targets = {name: _target(field) for name, field in fields.items()}
    for name, (target, _wrap) in targets.items():
        # Fields that do not fit their filter raise, whether or not the context sets it. A filter
        # that is not set restricts nothing, so this does not translate anything.
        _translate_filter(catalog[name], {}, target)
    nodes: list[FilterJSON] = []
    page_filter: F | None = None
    # Like the legacy views, only the first site filter that restricts the sites applies. If the
    # page does not map it, it is reported, and still keeps the others from querying sites the
    # user did not pick.
    site_filters = _site_filters(context)
    applied_site_filter = next(iter(site_filters), None)
    unapplied = {
        name
        for name, value in context.items()
        if name not in fields and name not in SITE_FILTERS and _restricts(catalog, name, value)
    }
    if applied_site_filter is not None and applied_site_filter not in fields:
        unapplied.add(applied_site_filter)
    for name, (target, wrap) in targets.items():
        if name in SITE_FILTERS and name != applied_site_filter:
            continue
        try:
            node = _translate_filter(catalog[name], context.get(name, {}), target)
            if node is None:
                continue
            candidate = [*nodes, wrap(node)]
            tree = all_of(candidate)
            assert tree is not None
            candidate_filter = page.validate(tree)
        except UntranslatableFilterError:
            unapplied.add(name)
            continue
        nodes, page_filter = candidate, candidate_filter

    # The other site filters are reported, unless they name every site that is queried: applying
    # them as well would not change the result.
    applied_sites = (
        None
        if applied_site_filter is None or applied_site_filter in unapplied
        else site_filters[applied_site_filter]
    )
    unapplied.update(
        name
        for name, sites in list(site_filters.items())[1:]
        if applied_sites is None or sites is None or not applied_sites <= sites
    )

    return ContextFilterTranslation(
        filter=page_filter,
        unapplied=[name for name in context if name in unapplied],
    )


def _target(
    field: PageField | NestedField[str, PageField],
) -> tuple[PageField, Callable[[FilterJSON], FilterJSON]]:
    """The page field a filter translates to, and how its condition is placed in the tree."""
    if isinstance(field, NestedField):
        return field.field, field.wrap
    return field, _as_is


def _as_is(node: FilterJSON) -> FilterJSON:
    return node


def _site_filters(context: VisualContext) -> dict[FilterName, frozenset[str] | None]:
    """The site filters that restrict the sites, in the order in which they apply, with the sites
    they name, or None if they name a site ID no page can take."""
    site_filters: dict[FilterName, frozenset[str] | None] = {}
    for name, ids in SITE_FILTERS.items():
        try:
            sites = ids(context.get(name, {}))
        except UntranslatableFilterError:
            # It names sites, just none a page can take: it is reported, not passed over.
            site_filters[name] = None
            continue
        if sites:
            site_filters[name] = frozenset(sites)
    return site_filters


def _translate_filter(
    legacy_filter: LegacyFilter | MultiFieldFilter, value: FilterHTTPVariables, field: PageField
) -> FilterJSON | None:
    """The condition the variables of a legacy filter mean on the field of the page, or the field
    of each of its roles. Raises a ``ValueError`` for fields that do not fit the filter."""
    if isinstance(legacy_filter, MultiFieldFilter):
        if isinstance(field, str) or field.keys() != legacy_filter.roles:
            raise ValueError(
                f"Expected the page fields of the roles {sorted(legacy_filter.roles)}, got {field!r}"
            )
        return legacy_filter.translate(value, field)
    if not isinstance(field, str):
        raise ValueError(f"Expected a single page field, got {field!r}")
    return legacy_filter(value, field)


def merge_contexts(
    context: VisualContext, conditions: VisualContext, *, tag_groups: Set[str]
) -> tuple[VisualContext, list[FilterName]]:
    """Add the filters of ``conditions`` to ``context``, e.g. the conditions a count is made of to
    the filters of the table row it is counted in. Return the merged context, and the filters of
    ``context`` it does not apply.

    A page shows one condition per field, so where both set the same filter, the merged one
    selects what both select: the same value, or the states both check. Where they cannot be
    combined, e.g. a flag set to the other value, the filter of ``conditions`` is applied and the
    one of ``context`` is returned. ``tag_groups`` are the IDs of the configured tag groups."""
    catalog = legacy_filters(tag_groups=tag_groups)
    merged = dict(context)
    not_applied: list[FilterName] = []
    for name, value in conditions.items():
        both = _select_both(catalog, name, context.get(name, {}), value)
        merged[name] = value if both is None else both
        if both is None:
            not_applied.append(name)
    return merged, not_applied


def _select_both(
    catalog: Mapping[FilterName, LegacyFilter | MultiFieldFilter],
    name: FilterName,
    value: FilterHTTPVariables,
    other: FilterHTTPVariables,
) -> FilterHTTPVariables | None:
    """The variables of the legacy filter ``name`` that select what both ``value`` and ``other``
    select, None if they cannot be expressed by one value of the filter."""
    if not _restricts(catalog, name, value):
        return other
    if not _restricts(catalog, name, other):
        return value
    legacy_filter = catalog.get(name)
    if isinstance(legacy_filter, StateChoice):
        return legacy_filter.intersect(value, other)
    if value == other:
        return other
    if legacy_filter is None:
        return None
    try:
        return (
            other
            if _field_independent_condition(legacy_filter, value)
            == _field_independent_condition(legacy_filter, other)
            else None
        )
    except UntranslatableFilterError:
        return None


def _restricts(
    catalog: Mapping[FilterName, LegacyFilter | MultiFieldFilter],
    name: FilterName,
    value: FilterHTTPVariables,
) -> bool:
    """Whether the variables of the legacy filter ``name`` restrict anything. A filter missing
    from the catalog restricts if it has any value."""
    if (legacy_filter := catalog.get(name)) is None:
        # Its kind is unknown, so "-1" is taken for an ignored tri-state flag.
        return has_any_value(value)
    try:
        return _field_independent_condition(legacy_filter, value) is not None
    except UntranslatableFilterError:
        return True


def _field_independent_condition(
    legacy_filter: LegacyFilter | MultiFieldFilter, value: FilterHTTPVariables
) -> FilterJSON | None:
    """The condition the variables of a legacy filter mean, on placeholder fields: what they
    select does not depend on the fields they would be mapped to. The field of each role of a
    filter that spans several fields is named after the role, so that conditions on different roles
    differ. Raises UntranslatableFilterError like the filter."""
    if isinstance(legacy_filter, MultiFieldFilter):
        return legacy_filter.translate(value, {role: role for role in legacy_filter.roles})
    return legacy_filter(value, "")
