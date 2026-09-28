"""Who is away today: the absence calendar's iCal feed parsed into name keys, and the marker for rows.

Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

from rich.cells import cell_len

from cwz.gmine.config import CFG


def two_cells(mark: str) -> str:
    """Pad a mark Rich measures as one cell, so every mark occupies exactly two.

    An absence mark sits directly in front of the reviewer name with no separator.
    🌴 gets away with that because East_Asian_Width=Wide makes it two cells to Rich
    and to the terminal alike. ⛱ (U+26F1) is Ambiguous: the terminal advances a
    single cell while the font paints the colour emoji across two, so its right half
    lands on the first letter of the name — and VS16 does not fix it, because the
    terminal ignores the qualifier and advances one cell anyway.

    So the marks default to Wide codepoints, and a narrow one set in gmine.toml gets
    a trailing space: somewhere for the glyph to spill that Rich also counts."""
    return mark if not mark or cell_len(mark) >= 2 else mark + " "


VACATION_MARK = two_cells(str(CFG.get("vacation_mark", "🌴")))
# A half day still means "here, but only partly" — an hourglass rather than a second
# holiday glyph, because what it actually tells you is that this one will take longer.
# Wide, so it cannot overdraw the name (see two_cells). Set it to VACATION_MARK to stop
# distinguishing them.
VACATION_HALF_MARK = two_cells(str(CFG.get("vacation_half_mark", "⏳")))
VACATION_ALIASES = {
    str(k).casefold(): ({str(v)} if isinstance(v, str) else {str(x) for x in v})
    for k, v in (CFG.get("vacation_aliases", {}) or {}).items()
}
# "[Time off] Jane Doe (½ last day)" — the tag says which calendar this is, the trailing
# (½ …) is a half-day annotation, not part of the name. It is captured, not discarded:
# it says WHICH end of the span is a half day ("½ first day", "½ last day", or both).
_ICAL_TIMEOFF = re.compile(r"^\[Time off\]\s*(.+?)(?:\s*\((½[^)]*)\))?$")
# "[Time off] Torsten Engler, Substitute: Lars Michelsen" — only the name before the
# comma is away. The substitute is the person *covering* the absence, so folding them in
# would mark the one reviewer guaranteed to be at work (and, since the derived key would
# span both names, leave the absent one unmarked).
_ICAL_SUBSTITUTE = re.compile(r",\s*Substitute:.*$")


_UMLAUT = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}
)


def _deaccent(s: str) -> set[str]:
    """The ASCII spellings a name might have been registered under.

    Both rules are needed and neither subsumes the other: Personio's "Frans Fürst" is
    Gerrit's frans.fuerst (German ü→ue) while "Luka Račić" is luka.racic (accent
    dropped). "Andreas Bösl" is andreas.boesl *and* displays as "Andreas Boesl", so
    without this his row would carry no mark at all."""
    strip = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return {
        s,
        s.translate(_UMLAUT),
        strip,
        "".join(
            c
            for c in unicodedata.normalize("NFKD", s.translate(_UMLAUT))
            if not unicodedata.combining(c)
        ),
    }


def absence_keys(name: str) -> set[str]:
    """Match keys for a person, so a Personio display name meets a Gerrit account.

    Gerrit reviewers carry both a username and a display name and gmine renders
    whichever it has, so a name has to match either: "Jane Doe" also yields
    "jane.doe", the username convention here. Each spelling is emitted in every
    plausible ASCII form (see _deaccent).

    Multi-part names have no single convention — real accounts here spell
    "Alejandro Yunta Hernandez" as alejandro.yunta (first surname), "David Carreto
    Fidalgo" as david.carretofidalgo (surnames run together) and "Won Tek Hong" as
    wontek.hong (given names run together) — so all of those forms are emitted.
    Nicknames (Alex for Alexander, Jay for Dhananjay) cannot be derived from the name
    at all; VACATION_ALIASES is the escape hatch for those."""
    n = " ".join(name.split())
    if not n:
        return set()
    keys: set[str] = set()
    for variant in _deaccent(n):
        keys |= {variant, variant.casefold()}
        parts = variant.casefold().replace("-", " ").split()
        if len(parts) < 2:
            continue
        first, last, rest = parts[0], parts[-1], parts[1:]
        keys |= {
            f"{first}.{last}",  # first.last (also first.middle-dropped)
            f"{first}.{rest[0]}",  # first surname of a compound one
            f"{first}.{''.join(rest)}",  # all surnames run together
            f"{''.join(parts[:-1])}.{last}",
        }  # given names run together
    return keys | VACATION_ALIASES.get(n.casefold(), set())


def is_absent(away: dict[str, bool], *ids: str | None) -> bool:
    """True if any of an account's identifiers (username, display name) is away today.

    Case-folded both ways because Personio spells names and Gerrit spells usernames.
    `away` is the {key: is_half_day} mapping from NET.absent_today(); membership testing a
    dict checks its keys, so this reads the same as it did against a plain set."""
    return bool(away) and any(i and (i in away or i.casefold() in away) for i in ids)


def absence_mark(away: dict[str, bool], *ids: str | None) -> str:
    """The marker for an account: full-day 🌴, half-day ⛱, or "" when present.

    A full day anywhere wins over a half day, so someone with a half day on one
    booking and a full day on another still reads as simply away."""
    if not away:
        return ""
    hits = [away[k] for i in ids if i for k in (i, i.casefold()) if k in away]
    if not hits:
        return ""
    return VACATION_HALF_MARK if all(hits) else VACATION_MARK


def parse_absences(text: str, today: date) -> dict[str, bool]:
    """{match key: is_half_day} for everyone whose time off covers `today`.

    Only `[Time off]` events count. The feed also carries a Baden-Württemberg public
    holiday calendar whose events name the holiday, not a person ("1. Weihnachtstag")
    — folding those in would invent people and, worse, mark reviewers in other
    countries as away on a German-state holiday."""
    out: dict[str, float] = {}  # match key -> days off today (0.5 = half)
    # RFC 5545 folds any line past 75 octets by inserting CRLF + one space or tab, so
    # unfold before parsing. The margin is thin rather than theoretical: the longest
    # SUMMARY in this feed is 72 octets, and a name plus ", Substitute: <name>" plus a
    # "(½ first day, ½ last day)" annotation goes past 75. A folded SUMMARY would parse
    # as a truncated name that matches nobody, dropping that absence with no error.
    text = text.replace("\r\n", "\n").replace("\n ", "").replace("\n\t", "")
    for block in text.split("BEGIN:VEVENT")[1:]:
        fields = {}
        for line in block.split("\n"):
            key, _, val = line.partition(":")
            fields[key.split(";")[0]] = val.strip()
        summary = _ICAL_SUBSTITUTE.sub("", fields.get("SUMMARY", ""))
        m = _ICAL_TIMEOFF.match(summary)
        if not m:
            continue
        try:
            # All-day events use VALUE=DATE and an *exclusive* DTEND, so one day off is
            # 0205→0206; a partial day is VALUE=DATE-TIME on a single date. Taking the
            # first 8 chars of each and treating DTEND as exclusive handles both, except
            # that a same-day DATE-TIME pair would collapse to an empty range — hence
            # the max() below.
            start, end = fields["DTSTART"], fields["DTEND"]
            lo = date(int(start[:4]), int(start[4:6]), int(start[6:8]))
            hi = date(int(end[:4]), int(end[4:6]), int(end[6:8]))
        except (KeyError, ValueError):
            continue
        if not lo <= today < max(hi, lo + timedelta(days=1)):
            continue
        # A "(½ first day)" / "(½ last day)" annotation applies only to that END of the
        # span — the days in between are full. A DATE-TIME event (a value longer than
        # YYYYMMDD) is a few hours on one date, so it is always partial.
        ann = m.group(2) or ""
        half = len(start) > 8 or (
            (today == lo and "first day" in ann)
            or (today == max(hi - timedelta(days=1), lo) and "last day" in ann)
        )
        for key in absence_keys(m.group(1)):
            out[key] = out.get(key, 0.0) + (0.5 if half else 1.0)
    # Two half-day bookings on one date add up to a whole day off, and that really
    # happens: one person in the feed holds a "(½ first day)" and a "(½ last day)"
    # booking on the same single-day span, i.e. away all day. Summing the fractions and
    # calling only a sub-1.0 total partial gets that right, where AND-ing "is it a half
    # day" flags would have marked him half-present. Safe against double counting
    # because the feed has no duplicate events (623 events, no repeated UID and no
    # repeated start/end/summary triple).
    return {k: v < 1.0 for k, v in out.items()}
