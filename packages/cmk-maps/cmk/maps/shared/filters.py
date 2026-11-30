#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Shared GUI↔daemon dyngroup Livestatus-filter validation for Checkmk Maps.

A dyngroup object carries a raw Livestatus filter that both the daemon
(``cmk.maps.backend``, at the map-schema layer) and the GUI
(``cmk.maps.gui``, before splicing it into an on-demand LQL query) must
sanitise identically — otherwise an escaped newline could smuggle in
``Stats:``/``Columns:``/``GET`` headers that change the query semantics or
exfiltrate data. Neither component may import the other (module-layer
boundary), so the allowlist lives here in ``cmk.maps.shared`` — the same seam as
``cmk.maps.shared.states`` / ``cmk.maps.shared.map_signature``.

The check itself is transport-neutral and raises ``ValueError``; the GUI
wraps it to re-raise ``MKUserError`` for its request context.
"""

import re
from collections.abc import Collection
from itertools import batched
from typing import Final, Literal

# Only the filter-combinator headers may appear; any other header (Stats:,
# Columns:, OutputFormat:, GET, AuthUser:, …) would change the query.
# Livestatus, and so NagVis, needs no space after the colon.
_FILTER_LINE_RE: Final = re.compile(r"(Filter|And|Or|Negate):\s*(.*)")

# ``splitlines()`` covers every real line terminator but not NUL, and ``.``
# matches one, so control characters are refused here.
_CONTROL_CHARS: Final = re.compile(r"[\x00-\x08\x0e-\x1f\x7f]")

# Everything ``splitlines()`` breaks on, plus the control bytes above.
_LINE_BREAKING: Final = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")

MEMBER_PATTERN_MAX_LENGTH: Final = 1024

# Each poll of a map sends the filter to every site. 64 KiB are about 2000 lines.
OBJECT_FILTER_MAX_BYTES: Final = 64 * 1024
# Six levels stay near 0.1 s on Livestatus for any filter up to the length limit.
FILTER_NESTING_MAX: Final = 6

ExcludedMembers = Literal["host_services", "hosts", "services"]


def normalize_object_filter(value: str) -> str:
    """Validate and canonicalise a dyngroup Livestatus filter.

    NagVis stores filters with literal ``\\n`` separators and unescapes them at
    query time, so a single Filter: line often arrives without a real newline.
    We normalise to real newlines and require every logical line to be a safe
    combinator header — otherwise an escaped newline could smuggle in
    ``Stats:``/``Columns:``/``GET`` headers (a naive ``[^\\n]+`` regex would let
    the literal ``\\n`` through untouched).

    Raises ``ValueError`` if the filter is too long or any line is not a safe
    combinator header.
    """
    if len(value.encode("utf-8")) > OBJECT_FILTER_MAX_BYTES:
        raise ValueError(f"object_filter is longer than {OBJECT_FILTER_MAX_BYTES} bytes")
    if _CONTROL_CHARS.search(value):
        raise ValueError("object_filter must not contain control characters")
    lines = [
        _normalized_filter_line(ln.strip())
        for ln in value.replace("\\n", "\n").splitlines()
        if ln.strip()
    ]
    if not lines:
        raise ValueError("object_filter must be one or more 'Filter: …' lines")
    if _nesting(lines) > FILTER_NESTING_MAX:
        raise ValueError(
            f"object_filter nests And:, Or: and Negate: deeper than {FILTER_NESTING_MAX} levels"
        )
    return "\n".join(lines) + "\n"


def _nesting(lines: list[str]) -> int:
    """How deep the combinators nest, counting a level where the operator changes.

    Livestatus merges an ``And:`` into an ``And:`` (and an ``Or:`` into an
    ``Or:``), so only a change of operator counts as a level. A malformed stack
    is left to the write check.
    """
    stack: list[tuple[str, int]] = []
    for line in lines:
        header, _, argument = line.partition(":")
        if header == "Filter":
            stack.append(("", 0))
        elif header == "Negate":
            if stack:
                stack.append(("Negate", stack.pop()[1] + 1))
        else:
            count = min(int(argument), len(stack))
            children = [stack.pop() for _ in range(count)]
            stack.append((header, max((d + (op != header) for op, d in children), default=0)))
    return max((d for _, d in stack), default=0)


def _normalized_filter_line(line: str) -> str:
    if (match := _FILTER_LINE_RE.fullmatch(line)) is None:
        raise ValueError("object_filter must be one or more 'Filter: …' lines")
    header, argument = match.groups()
    if header == "Negate":
        # Livestatus refuses an argument here.
        return "Negate:"
    if not argument:
        raise ValueError(f"'{header}:' needs an argument")
    # Not ``str.isdigit()``: it takes digits Livestatus does not, like "²".
    if header in ("And", "Or") and not re.fullmatch(r"[0-9]+", argument):
        raise ValueError(f"'{header}:' needs the number of lines it combines")
    return f"{header}: {argument}"


def validate_member_pattern(value: str) -> str:
    """Validate a NagVis ``exclude_members``/``exclude_member_states`` pattern.

    The pattern is a Livestatus regex on member names, ``host~~service`` for a
    service of a group's host. It goes into a ``Filter:`` line as it is, so it
    must stay one line: a second one could add an ``Or:`` that makes the group
    condition optional. Raises ``ValueError``, also for an empty pattern.
    """
    pattern = value.strip()
    if not pattern:
        raise ValueError("empty member pattern")
    if len(pattern) > MEMBER_PATTERN_MAX_LENGTH:
        raise ValueError(f"member pattern longer than {MEMBER_PATTERN_MAX_LENGTH} characters")
    # A literal ``\n`` counts too: dyngroup filters turn it into a line break.
    if _LINE_BREAKING.search(pattern) or "\\n" in pattern:
        raise ValueError("member pattern must be a single line")
    return pattern


def optional_member_pattern(value: str | None) -> str | None:
    """:func:`validate_member_pattern` for an optional field: blank means none."""
    if value is None or not value.strip():
        return None
    return validate_member_pattern(value)


def bound_type_of(
    object_type: str,
    line_object_type: str | None,
    service_description: str | None,
    object_types: str | None = None,
) -> str:
    """The type of the object whose state an object shows; a line names it or
    implies it, a grid's members are of the type it adds."""
    if object_type == "grid":
        return object_types or "host"
    if object_type != "line":
        return object_type
    return line_object_type or ("service" if service_description else "host")


def check_host_member_patterns(bound_type: str, *patterns: str | None) -> None:
    """Reject ``host~~service`` on a host, whose patterns name its services.

    NagVis ignores such a pattern there; storing it would only look like it works.
    """
    if bound_type == "host" and any(p and "~~" in p for p in patterns):
        raise ValueError("a host's member pattern names its services; host~~service does not apply")


# The names one regular expression holds. The core compiles each with RE2,
# which slows down well before it refuses a larger one.
_NAMES_PER_EXPRESSION: Final = 1000


def one_of(column: str, names: Collection[str]) -> str:
    """The Livestatus filter matching *column* to any of *names*, at least one.

    Only a single name uses the core's index. Several are matched by regular
    expressions, as ``cmk.gui.nodevis`` does: ORed names would each be compared
    with every row.
    """
    # A newline would end the filter line, as ``lqencode`` knows.
    encoded = sorted({name.replace("\n", "") for name in names})
    if len(encoded) == 1:
        return f"Filter: {column} = {encoded[0]}\n"
    chunks = list(batched(encoded, _NAMES_PER_EXPRESSION))
    lines = "".join(
        f"Filter: {column} ~ ^(?:{'|'.join(map(re.escape, chunk))})$\n" for chunk in chunks
    )
    return lines + (f"Or: {len(chunks)}\n" if len(chunks) > 1 else "")


def wildcard_pattern(needle: str) -> str:
    """The regular expression for *needle* as the map search reads it: literal,
    except that ``*`` stands for any run of characters."""
    # A newline would end the filter line, as ``lqencode`` knows.
    return ".*".join(re.escape(part.replace("\n", "")) for part in needle.split("*"))


def excluded_members_filter(members: ExcludedMembers, pattern: str) -> str:
    """The Livestatus filter lines NagVis adds to leave out members matching *pattern*.

    *members* names what the query returns: a host's services, a group's hosts,
    or a group's services. A ``host~~service`` pattern only applies to services
    of a group; like NagVis, it leaves a host's services and a group's hosts
    alone. *pattern* must have passed :func:`validate_member_pattern`.
    """
    host, sep, rest = pattern.partition("~~")
    if members == "host_services":
        return "" if sep else f"Filter: description !~~ {pattern}\n"
    if members == "hosts":
        return "" if sep else f"Filter: name !~~ {pattern}\n"
    if not sep:
        return f"Filter: host_name !~~ {pattern}\n"
    # NagVis negates "host matches and service matches"; this is the same as
    # "host does not match or service does not match". It reads only two parts.
    service = rest.split("~~")[0]
    lines = [
        f"Filter: {column} !~~ {part}\n"
        for column, part in (("host_name", host), ("description", service))
        if part
    ]
    return "".join(lines) + ("Or: 2\n" if len(lines) == 2 else "")
