#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import assert_never, Literal

type AreaBase = Literal["zero", "previous_area"]


@dataclass(frozen=True, kw_only=True)
class LineLayout:
    """Draws each series of the curve as a line of its own."""

    inverse: bool


@dataclass(frozen=True, kw_only=True)
class AreaLayout:
    """Fills each series of the curve, from where its base says the series starts."""

    base: AreaBase
    inverse: bool


type CurveLayout = LineLayout | AreaLayout


@dataclass(frozen=True, kw_only=True)
class AreaSeries[SeriesT]:
    """The series of an area curve, and whether its source fans out into one series per match."""

    layout: AreaLayout
    series: Sequence[SeriesT]
    fans_out: bool


@dataclass(frozen=True, kw_only=True)
class StackOf[SeriesT]:
    members: Sequence[SeriesT]
    inverse: bool


def stacks_of[SeriesT](areas: Iterable[AreaSeries[SeriesT]]) -> Sequence[StackOf[SeriesT]]:
    """The series of the areas, grouped into stacks in the order the stacks open."""
    opened: list[tuple[list[SeriesT], bool]] = []
    open_on_side: dict[bool, list[SeriesT]] = {}

    def open_stack(inverse: bool) -> list[SeriesT]:
        members: list[SeriesT] = []
        opened.append((members, inverse))
        open_on_side[inverse] = members
        return members

    for area in areas:
        if not area.series:
            continue
        inverse = area.layout.inverse
        match area.layout.base:
            case "zero":
                for one in area.series:
                    open_stack(inverse).append(one)
                if area.fans_out:
                    del open_on_side[inverse]
            case "previous_area":
                members = open_on_side.get(inverse)
                if members is None:
                    members = open_stack(inverse)
                members.extend(area.series)
            case other:
                assert_never(other)
    return [StackOf(members=members, inverse=inverse) for members, inverse in opened]
