#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The kinds of relation two hosts can have, how each end of one is worded, and what gives it away.

A kind is an object with its readings as fields, so the one table below decides what the host
dialog offers, what a contradiction message says, what the monitoring calls a related host, and
what the relation detection proposes. A further kind is one more entry here; nothing else
enumerates them.

Only the ids of a kind and of a direction are stored (see :mod:`cmk.gui.utils.host_relations`),
so the wording stays free to change and to be translated. That is also why this is a module of
its own: the wording is lazily translated and needs ``_l``, which the wire-format module below
it (standard library and ``cmk.ccc`` only) cannot import.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from cmk.gui.i18n import _l
from cmk.gui.utils.host_relations import RelationDirection, RelationLink
from cmk.web.utils.speaklater import LazyString

#: What a host name puts between its parts. A relation word is one whole part of a name,
#: so a word carrying one of these could never be read out of one.
NAME_SEPARATORS: Final = "-_."


def is_name_token(token: str) -> bool:
    """Whether this word can be read out of a host name at all."""
    return bool(token) and not any(separator in token for separator in NAME_SEPARATORS)


@dataclass(frozen=True)
class NameEvidence:
    """How a host name says that its host sits at one end of this relation.

    ``tokens`` are the words a name carries for it - "ilo" and "idrac" for a management
    board - and ``direction`` is the end a host carrying one of them sits at. A kind that
    leaves this out is simply not detected from host names; nothing else has to know.

    The words a kind declares are the ones its vendors habitually use: where a fleet's names
    carry one, the relation detection offers it as this kind already. What a scan reads are
    the words the user confirmed.
    """

    tokens: Sequence[str]
    direction: RelationDirection

    def __post_init__(self) -> None:
        for token in self.tokens:
            if not is_name_token(token):
                raise ValueError(f"Not a word a host name can carry: {token!r}")


@dataclass(frozen=True)
class RelationEnd:
    """How the host sitting at one end of a relation is worded.

    Both readings are needed because the GUI uses both: the direction of a row in the host dialog
    is a sentence about the host being edited, while a card in the monitoring and the message
    refusing a contradiction name the host itself.
    """

    row: LazyString
    """The direction of a dialog row, read towards the related host: "is management board of"."""

    noun: LazyString
    """The host sitting at this end: "Management board"."""

    plural: LazyString
    """Several hosts sitting at this end, as a list of them is headed: "Management boards"."""


@dataclass(frozen=True)
class DirectedRelationKind:
    """A relation that reads differently from each side.

    ``parent`` is the managing, standing-for end and ``child`` the one it stands for.
    ``end(direction).noun`` names the host that *sits* at ``direction`` - so the storing host of a
    link calls itself ``end(link["direction"]).noun`` and its counterpart
    ``end(reverse_direction(link["direction"])).noun``.
    """

    id: str
    title: LazyString
    parent: RelationEnd
    child: RelationEnd
    name_evidence: NameEvidence | None = None

    def __post_init__(self) -> None:
        _validate_kind_id(self.id)
        _validate_name_evidence(self.id, self.name_evidence, self.directions())

    def directions(self) -> Sequence[RelationDirection]:
        return ("parent", "child")

    def end(self, direction: RelationDirection) -> RelationEnd:
        match direction:
            case "parent":
                return self.parent
            case "child":
                return self.child
            case "symmetric":
                raise ValueError(f"Relation kind {self.id!r} has no symmetric end.")


@dataclass(frozen=True)
class SymmetricRelationKind:
    """A relation that reads the same from both sides, like "is peer of".

    Both hosts store the same direction, so there is one wording rather than two.
    """

    id: str
    title: LazyString
    peer: RelationEnd
    name_evidence: NameEvidence | None = None

    def __post_init__(self) -> None:
        _validate_kind_id(self.id)
        _validate_name_evidence(self.id, self.name_evidence, self.directions())

    def directions(self) -> Sequence[RelationDirection]:
        return ("symmetric",)

    def end(self, direction: RelationDirection) -> RelationEnd:
        if direction != "symmetric":
            raise ValueError(f"Relation kind {self.id!r} has no {direction!r} end.")
        return self.peer


RelationKind = DirectedRelationKind | SymmetricRelationKind


def _validate_name_evidence(
    kind_id: str, evidence: NameEvidence | None, directions: Sequence[RelationDirection]
) -> None:
    """A kind that says which end its names give away has to have that end.

    Asked here rather than where a proposal is built, so that a malformed entry is refused
    at the entry and not halfway through a scan.
    """
    if evidence is not None and evidence.direction not in directions:
        raise ValueError(f"Relation kind {kind_id!r} has no end {evidence.direction!r}.")


def _validate_kind_id(kind_id: str) -> None:
    """A kind id ends up in the name of a relation end, which has to be an identifier."""
    if not kind_id.isidentifier():
        raise ValueError(f"Relation kind id must be an identifier: {kind_id!r}")


#: Every kind of relation this version knows, by id. The one place a further kind goes: the dialog
#: rows, the reverse mapping and the grouping of contradictions all follow from it. Its order is
#: the order related hosts are listed in (see :func:`end_order`).
RELATION_KINDS: Final[Mapping[str, RelationKind]] = {
    kind.id: kind
    for kind in (
        DirectedRelationKind(
            id="management",
            title=_l("Management board"),
            parent=RelationEnd(
                row=_l("is management board of"),
                noun=_l("Management board"),
                plural=_l("Management boards"),
            ),
            child=RelationEnd(row=_l("is OS host of"), noun=_l("OS host"), plural=_l("OS hosts")),
            # What vendors call the board that sits in a host, as it turns up in host
            # names: "srv-01-ilo", "idrac.srv-01". A host carrying one of these is the
            # board, which is the parent end of this kind.
            name_evidence=NameEvidence(
                tokens=(
                    "ilo",
                    "ilom",
                    "idrac",
                    "drac",
                    "imm",
                    "xcc",
                    "irmc",
                    "cimc",
                    "bmc",
                    "ipmi",
                    "oa",
                    "mgmt",
                ),
                direction="parent",
            ),
        ),
    )
}


def kind_accepts(
    kind_id: str,
    direction: RelationDirection,
    *,
    kinds: Mapping[str, RelationKind] = RELATION_KINDS,
) -> bool:
    """Whether ``kinds`` - by default the ones this version knows - has ``kind_id`` with such an end.

    Both halves are the same question for a reader: a link it cannot place is one it has to skip,
    whether the kind is from a later version or the direction does not belong to the kind it
    names.
    """
    kind = kinds.get(kind_id)
    return kind is not None and direction in kind.directions()


def end_order(
    kind_id: str,
    direction: RelationDirection,
    *,
    kinds: Mapping[str, RelationKind] = RELATION_KINDS,
) -> tuple[int, int]:
    """Where the hosts sitting at this end come in a list of related hosts.

    By kind as ``kinds`` lists them, then by end as the kind lists its directions - so a host's
    management boards come before its OS hosts. Only for an end :func:`kind_accepts`.
    """
    kind = kinds[kind_id]
    return list(kinds).index(kind_id), list(kind.directions()).index(direction)


def known_relations(
    links: Iterable[RelationLink],
    *,
    kinds: Mapping[str, RelationKind] = RELATION_KINDS,
    on_unknown: Callable[[RelationLink], None] = lambda _link: None,
) -> list[RelationLink]:
    """The links whose kind and direction ``kinds`` can place.

    The others are reported rather than rejected: a link of a later version must not cost a host
    the rest of its relations, the same forward-compatibility rule
    :func:`cmk.gui.utils.host_relations.parse_relations_value` applies to the direction.
    """
    known = []
    for link in links:
        if kind_accepts(link["kind"], link["direction"], kinds=kinds):
            known.append(link)
        else:
            on_unknown(link)
    return known
