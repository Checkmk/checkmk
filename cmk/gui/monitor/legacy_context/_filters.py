#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The kinds of legacy filters, each reading the variables of one filter of the legacy visuals.

A kind is configured with the variables the legacy filter keeps its value in; the page field the
condition targets is given at translation time, so that every page shares the same definition of
a legacy filter.
"""

import re
import time
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass
from typing import cast, Literal

from cmk.gui.type_defs import FilterHTTPVariables

IGNORED_TRISTATE = "-1"


def has_any_value(value: FilterHTTPVariables) -> bool:
    """Check whether a legacy filter has any value set, not counting an ignored tri-state flag."""
    return any(text and text != IGNORED_TRISTATE for text in value.values())


# The pages treat a trailing "*" as a prefix match, the legacy filters match it literally.
_WILDCARD = "*"
_LABEL_SEPARATOR = ":"

type FilterJSON = dict[str, object]

# How a label or a group of labels is joined to the ones before it.
type _Operator = Literal["and", "or", "not"]


class UntranslatableFilterError(Exception):
    pass


# The part a page field plays in a legacy filter that spans several fields, e.g. the name and the
# alias of a host.
type FieldRole = Literal["name", "alias", "warn", "crit", "pending", "unknown", "service", "host"]

# The page field for each role of a legacy filter that spans several fields.
type FieldsByRole[F: str] = Mapping[FieldRole, F]

# The page field a legacy filter targets, or the page field of each of its roles.
type PageField = str | FieldsByRole[str]

# The condition on a page field that the variables of a legacy filter mean, None if they restrict
# nothing. Raises UntranslatableFilterError if a page cannot express it.
type LegacyFilter = Callable[[FilterHTTPVariables, str], FilterJSON | None]

# The site IDs the variables of a legacy site filter name, none if they restrict nothing. Raises
# UntranslatableFilterError for an ID no page can take.
type SiteIds = Callable[[FilterHTTPVariables], list[str]]


@dataclass(frozen=True)
class MultiFieldFilter:
    """A legacy filter that spans several page fields, e.g. a host's name and alias. It names a
    role for each of them, and ``translate`` gets the field the page maps each role to."""

    roles: frozenset[FieldRole]
    translate: Callable[[FilterHTTPVariables, FieldsByRole[str]], FilterJSON | None]


def text(var: str, *, negatable: bool = True) -> LegacyFilter:
    """A legacy regular expression filter ("~~"), negated by a "neg_" variable unless the legacy
    filter has none, in which case that variable is ignored. The pages' "contains" is the same
    case-insensitive match."""

    def translate_text(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if not (pattern := value.get(var, "")):
            return None
        # Best effort: Livestatus matches with RE2, so a pattern only RE2 rejects (e.g. a
        # lookahead or a backreference) still passes here and fails in the query.
        try:
            re.compile(pattern)
        except re.error as exc:
            raise UntranslatableFilterError from exc
        return _negate_if(
            _condition(field, "contains", pattern), negatable and _negated(var, value)
        )

    return translate_text


def exact_text(var: str) -> LegacyFilter:
    """A legacy "=" filter, negated by a "neg_" variable. The pages offer no equality operator;
    an anchored, escaped expression is equivalent."""

    def translate_exact_text(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if not (exact := value.get(var, "")):
            return None
        node = _condition(field, "matches", f"^{re.escape(exact)}$")
        return _negate_if(node, _negated(var, value))

    return translate_exact_text


def address(var: str) -> LegacyFilter:
    """A legacy address filter: an exact address, or a prefix of one."""

    def translate_address(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if not (addr := value.get(var, "")):
            return None
        prefix = value.get(f"{var}_prefix") == "yes"
        return _condition(
            field, "matches", f"^{re.escape(addr)}" if prefix else f"^{re.escape(addr)}$"
        )

    return translate_address


def site_ids(var: str, *, separator: str | None = None) -> SiteIds:
    """The site IDs a legacy site filter names: a single site, or several separated by
    ``separator``."""

    def read_site_ids(value: FilterHTTPVariables) -> list[str]:
        sites = _names(value.get(var, ""), separator)
        # Unlike the text fields, the pages accept any site ID, which would match no site.
        if any("\n" in site_id for site_id in sites):
            raise UntranslatableFilterError
        return sites

    return read_site_ids


def site(ids: SiteIds) -> LegacyFilter:
    """A legacy site filter: the site is one of the IDs it names."""

    def translate_site(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if not (sites := ids(value)):
            return None
        return _condition(field, "one_of", sites)

    return translate_site


def name_list(var: str, *, separator: str | None = "|") -> LegacyFilter:
    """A legacy filter for names, e.g. groups, of which an object has to have one: a single name,
    or several separated by ``separator``. Negated, it has none of them, as the legacy "!>=" lines
    joined by "And" mean."""

    def translate_name_list(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        raw = value.get(var, "")
        if not (names := _names(raw, separator)):
            # Nothing but separators names nothing: the legacy filter matches no object with it,
            # or, negated, every object, which is no filter.
            if raw.strip() and not _negated(var, value):
                raise UntranslatableFilterError
            return None
        node = _condition(field, "one_of", _literal(names))
        return _negate_if(node, _negated(var, value))

    return translate_name_list


def setup_folders(var: str, *, separator: str | None = None) -> LegacyFilter:
    """A legacy Setup folder filter: the host is in one of the folders it names by path, or in a
    subfolder of one. A path ending in "/" names the folder without its subfolders. The root
    folder, "" or "/", restricts nothing. A page rejects "*", the virtual host tree's wildcard, as
    no folder name."""

    def translate_setup_folders(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        return any_of(
            [
                _condition(field, "eq", path.removesuffix("/"))
                if path.endswith("/")
                else _condition(field, "within", path)
                for path in _names(value.get(var, ""), separator)
                if path != "/"
            ]
        )

    return translate_setup_folders


def flag(var: str) -> LegacyFilter:
    """A legacy tri-state filter: "1" for yes, "0" for no, anything else for either."""

    def translate_flag(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if (pick := value.get(var, IGNORED_TRISTATE)) not in ("0", "1"):
            return None
        return _condition(field, "eq", pick == "1")

    return translate_flag


# Compared and hashed by identity: ``states`` is a mapping, which cannot be hashed.
@dataclass(frozen=True, eq=False)
class StateChoice:
    """Legacy state checkboxes, one variable per state, mapped to the state it checks. None or
    all of them checked means no filter."""

    states: Mapping[str, str]

    def __call__(self, value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        picked = [state for var, state in self.states.items() if value.get(var)]
        if not picked or len(picked) == len(self.states):
            return None
        return _condition(field, "one_of", picked)

    def intersect(
        self, value: FilterHTTPVariables, other: FilterHTTPVariables
    ) -> FilterHTTPVariables | None:
        """The variables that check the states both ``value`` and ``other`` check, None if they
        check none in common. Both have to restrict the states: unchecking every box would mean
        no filter."""
        both = {var: "on" if value.get(var) and other.get(var) else "" for var in self.states}
        return both if any(both.values()) else None


def number_range(ident: str) -> LegacyFilter:
    """A legacy range filter with "_from" and "_until" bounds, each optional."""

    def translate_number_range(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        return all_of(
            [
                _condition(field, op, bound)
                for op, suffix in (("gte", "_from"), ("lte", "_until"))
                if (bound := _bound(value.get(f"{ident}{suffix}", ""))) is not None
            ]
        )

    return translate_number_range


def time_range(ident: str) -> LegacyFilter:
    """A legacy time range filter with "_from" and "_until" bounds, each optional. A "_range"
    variable tells what a bound is: a time ago, in the unit that many seconds long, "abs" for a
    date, "ts" for a date and time, or "unix" for a Unix timestamp. Dates and times are the ones
    of the server, and a time ago is counted from the time of the translation."""

    def translate_time_range(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        now = int(time.time())
        return all_of(
            [
                _condition(field, op, bound)
                for op, suffix in (("gte", "_from"), ("lte", "_until"))
                if (bound := _time_bound(value, f"{ident}{suffix}", now)) is not None
            ]
        )

    return translate_time_range


def address_family(var: str) -> LegacyFilter:
    """The legacy filter for hosts configured with an IPv4-only ("4") or IPv6-only ("6") address
    family. Dual-stack hosts match neither. Any other value, "both" among them, means no filter."""

    def translate_address_family(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if (family := value.get(var, "")) not in ("4", "6"):
            return None
        return _condition(field, "all_of", [_label_pair("address_family", f"ip-v{family}-only")])

    return translate_address_family


def address_families(var: str) -> LegacyFilter:
    """The legacy filter for the IP versions a host has an address of: "4" or "6" for those with
    at least that one, "both" for those with either, "4_only" or "6_only" for those with just that
    one. Any other value, "" among them, means no filter."""

    def translate_address_families(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        def has(tag: str) -> FilterJSON:
            return _condition(field, "all_of", [tag])

        match value.get(var, ""):
            case "4":
                return has(_IP_V4_TAG)
            case "6":
                return has(_IP_V6_TAG)
            case "both":
                return _condition(field, "one_of", [_IP_V4_TAG, _IP_V6_TAG])
            case "4_only":
                return all_of([has(_IP_V4_TAG), _not(has(_IP_V6_TAG))])
            case "6_only":
                return all_of([has(_IP_V6_TAG), _not(has(_IP_V4_TAG))])
            case _:
                return None

    return translate_address_families


def aux_tags(prefix: str) -> LegacyFilter:
    """The legacy filter for auxiliary tags: a numbered variable for each tag a host has to have,
    negated by a "_neg" variable of its own. Like in the legacy filter, an empty number is skipped
    and the first number that is missing ends the list. An auxiliary tag is a tag of its own
    group."""

    def translate_aux_tags(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        nodes: list[FilterJSON] = []
        num = 0
        while (tag := value.get(f"{prefix}_{num}")) is not None:
            if tag:
                node = _condition(field, "all_of", [_label_pair(tag, tag)])
                nodes.append(_negate_if(node, bool(value.get(f"{prefix}_{num}_neg"))))
            num += 1
        return all_of(nodes)

    return translate_aux_tags


def tags(prefix: str, groups: Set[str]) -> LegacyFilter:
    """The legacy filter for tags: a row for each tag a host has to have, or not to have, made of
    the tag group, an operator and the tag. The operator "is" selects the hosts that have the tag,
    any other one the hosts that have not. Like in the legacy filter, a row without an operator is
    skipped and the first row without a tag group ends the list.

    The legacy filter skips a row of a tag group that is not configured, which would show more
    hosts than were asked for. Here it is reported, like a row without a tag: a page cannot ask for
    the hosts that have no tag of a group, and ``groups`` are the IDs of the tag groups that are
    configured."""

    def translate_tags(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        nodes: list[FilterJSON] = []
        num = 0
        while group := value.get(f"{prefix}_{num}_grp"):
            operator = value.get(f"{prefix}_{num}_op")
            tag = value.get(f"{prefix}_{num}_val", "")
            num += 1
            if not operator:
                continue
            if group not in groups:
                raise UntranslatableFilterError
            node = _condition(field, "all_of", [_label_pair(group, tag)])
            nodes.append(_negate_if(node, operator != "is"))
        return all_of(nodes)

    return translate_tags


def label_value(var: str, key: str) -> LegacyFilter:
    """A legacy filter for the value of the label ``key``: the hosts that have it."""

    def translate_label_value(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        if not (label := value.get(var, "")):
            return None
        return _condition(field, "all_of", [_label_pair(key, label)])

    return translate_label_value


def label_groups(prefix: str) -> LegacyFilter:
    """The legacy filter for labels: groups of labels, in which each label is joined to the ones
    before it by "and", "or" or "not", and each group is joined to the ones before it the same
    way. Empty labels and groups are skipped, like in the legacy filter."""

    def translate_label_groups(value: FilterHTTPVariables, field: str) -> FilterJSON | None:
        groups: list[tuple[_Operator, FilterJSON]] = []
        for group_number in range(1, _count(f"{prefix}_count", value) + 1):
            group_prefix = f"{prefix}_{group_number}"
            label_count = _count(f"{group_prefix}_vs_count", value)
            group_operator = _operator(f"{group_prefix}_bool", value)
            labels: list[tuple[_Operator, FilterJSON]] = []
            for label_number in range(1, label_count + 1):
                label_prefix = f"{group_prefix}_vs_{label_number}"
                operator = _operator(f"{label_prefix}_bool", value)
                if label := value.get(f"{label_prefix}_vs"):
                    labels.append((operator, _label_condition(field, label)))
            if (group := _combine(labels)) is not None:
                groups.append((group_operator, group))
        return _combine(groups)

    return translate_label_groups


def any_text(var: str, *, roles: Sequence[FieldRole]) -> MultiFieldFilter:
    """A legacy regular expression filter that matches if the text is in any of the fields of the
    ``roles``, e.g. a host's name or alias. It cannot be negated."""
    in_one_field = text(var, negatable=False)

    def translate_any_text(
        value: FilterHTTPVariables, fields: FieldsByRole[str]
    ) -> FilterJSON | None:
        return any_of(
            [node for role in roles if (node := in_one_field(value, fields[role])) is not None]
        )

    return MultiFieldFilter(frozenset(roles), translate_any_text)


def flag_on_any(var: str, *, roles: Sequence[FieldRole]) -> MultiFieldFilter:
    """A legacy tri-state filter that is on if the flag of any of the ``roles`` is, e.g. a
    service or its host being in downtime: "1" for any of them on, "0" for all of them off,
    anything else for either."""

    def translate_flag_on_any(
        value: FilterHTTPVariables, fields: FieldsByRole[str]
    ) -> FilterJSON | None:
        match value.get(var, IGNORED_TRISTATE):
            case "1":
                return any_of([_condition(fields[role], "eq", True) for role in roles])
            case "0":
                return all_of([_condition(fields[role], "eq", False) for role in roles])
            case _:
                return None

    return MultiFieldFilter(frozenset(roles), translate_flag_on_any)


def any_count_above_zero(counts: Mapping[str, FieldRole]) -> MultiFieldFilter:
    """Legacy checkboxes for kinds of objects to count, one variable per kind, of which at least
    one has to be there. None or all of them checked means no filter. ``counts`` maps each variable
    to the role of the field that counts the objects of its kind."""

    def translate_any_count_above_zero(
        value: FilterHTTPVariables, fields: FieldsByRole[str]
    ) -> FilterJSON | None:
        picked = [fields[role] for var, role in counts.items() if value.get(var)]
        if not picked or len(picked) == len(counts):
            return None
        return any_of([_condition(picked_field, "gt", 0) for picked_field in picked])

    return MultiFieldFilter(frozenset(counts.values()), translate_any_count_above_zero)


def all_of(nodes: Sequence[FilterJSON]) -> FilterJSON | None:
    """Join ``nodes`` in one "and". The children of a node that is an "and" itself are joined
    instead of it, so the tree stays flat. A child that is already there is not joined again: two
    legacy filters can mean the same condition, e.g. a service not in downtime, and a page can
    show it only once."""
    children: list[FilterJSON] = []
    for child in (child for node in nodes for child in get_top_level_nodes(node)):
        if child not in children:
            children.append(child)
    if len(children) < 2:
        return children[0] if children else None
    return {"type": "and", "children": children}


def get_top_level_nodes(node: FilterJSON) -> list[FilterJSON]:
    """Return the nodes that all have to match for ``node`` to match: the children of an "and",
    else ``node`` itself."""
    children = node.get("children")
    if node.get("type") == "and" and isinstance(children, list):
        return cast(list[FilterJSON], children)
    return [node]


def any_of(nodes: Sequence[FilterJSON]) -> FilterJSON | None:
    if len(nodes) < 2:
        return nodes[0] if nodes else None
    return {"type": "or", "children": list(nodes)}


def _bound(number: str) -> int | None:
    if not number:
        return None
    try:
        return int(number)
    except ValueError as exc:
        raise UntranslatableFilterError from exc


def _time_bound(value: FilterHTTPVariables, var: str, now: int) -> int | None:
    text, range_name = value.get(var, ""), value.get(f"{var}_range")
    # Like the legacy filter, a bound without its range is none. The legacy filter would fail on
    # an empty date, which is what the form sends for a bound that was not set.
    if not text or range_name is None:
        return None
    try:
        match range_name:
            case "ts":
                bound = int(time.mktime(time.strptime(text, "%Y-%m-%d %H:%M:%S")))
            case "abs":
                bound = int(time.mktime(time.strptime(text, "%Y-%m-%d")))
            case "unix":
                bound = int(text)
            case _:
                # A time ago: the number of units, each as many seconds long as the range says.
                bound = now - int(text) * int(range_name)
    except (ValueError, OverflowError) as exc:
        raise UntranslatableFilterError from exc
    # Livestatus reads the bound of a time column as a 32 bit integer (atoi into an int32_t) and
    # wraps what does not fit, so the filter would match something else than what was asked for.
    if not -(2**31) <= bound < 2**31:
        raise UntranslatableFilterError
    return bound


def _negated(var: str, value: FilterHTTPVariables) -> bool:
    return bool(value.get(f"neg_{var}"))


def _names(raw: str, separator: str | None) -> list[str]:
    if not (raw := raw.strip()):
        return []
    return [name for name in dict.fromkeys(raw.split(separator) if separator else [raw]) if name]


def _condition(field: str, op: str, value: object) -> FilterJSON:
    return {"type": "condition", "field": field, "op": op, "value": value}


def _count(var: str, value: FilterHTTPVariables) -> int:
    try:
        return int(value.get(var) or "0")
    except ValueError as exc:
        raise UntranslatableFilterError from exc


def _operator(var: str, value: FilterHTTPVariables) -> _Operator:
    match value.get(var, "and"):
        case "and" | "or" | "not" as operator:
            return operator
        case _:
            raise UntranslatableFilterError


def _combine(operands: Sequence[tuple[_Operator, FilterJSON]]) -> FilterJSON | None:
    """Join operands by the operator each comes with, as the legacy label filter does: "or"
    starts a new alternative, "and" and "not" (meaning "and not") extend the current one. The
    operator of the first operand only counts if it is "not"."""
    alternatives: list[list[FilterJSON]] = []
    for position, (operator, node) in enumerate(operands):
        term = _negate_if(node, operator == "not")
        if position == 0 or operator == "or":
            alternatives.append([term])
        else:
            alternatives[-1].append(term)
    return any_of([alternative for terms in alternatives if (alternative := all_of(terms))])


def _label_condition(field: str, label: str) -> FilterJSON:
    key, separator, value = label.partition(_LABEL_SEPARATOR)
    if not separator:
        raise UntranslatableFilterError
    return _condition(field, "all_of", [_label_pair(key, value)])


def _label_pair(key: str, value: str) -> str:
    """A label or tag as the pages write it. A page ends the key at the first colon and reads a
    trailing "*" as a prefix match, where the legacy filters are exact."""
    if not key or not value or _LABEL_SEPARATOR in key or value.endswith(_WILDCARD):
        raise UntranslatableFilterError
    return f"{key}{_LABEL_SEPARATOR}{value}"


_IP_V4_TAG = _label_pair("ip-v4", "ip-v4")
_IP_V6_TAG = _label_pair("ip-v6", "ip-v6")


def _literal(names: Sequence[str]) -> list[str]:
    if any(name.endswith(_WILDCARD) for name in names):
        raise UntranslatableFilterError
    return list(names)


def _not(node: FilterJSON) -> FilterJSON:
    return {"type": "not", "child": node}


def _negate_if(node: FilterJSON, negate: bool) -> FilterJSON:
    return _not(node) if negate else node
