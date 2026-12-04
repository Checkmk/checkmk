# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="type-arg"

"""Diffs: fetching a file's diff, collapsing and highlighting it, word-level emphasis."""

from __future__ import annotations

import re

from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from ._config import CFG, CTX, FAKE, UI
from ._net import gerrit


async def file_diff(num: int, ps: int, path: str, base: int | None = None) -> list[tuple]:
    """Full-file diff entries: (kind, a_no, b_no, code). kind ∈ ctx/del/add/gap;
    gap = lines the server collapsed (shouldn't happen with context=ALL)."""
    if FAKE:
        return [
            ("ctx", 9, 9, "import os"),
            ("ctx", 10, 10, "def foo():"),
            ("del", 11, None, "    old line"),
            ("add", None, 11, "    new line"),
            ("ctx", 12, 12, "    return bar"),
            ("ctx", 13, 13, ""),
            ("ctx", 14, 14, "x = 1"),
        ]
    # against patchset <base> instead of the parent: the interdiff
    content = (await (await gerrit()).file_diff(num, path, revision=ps, base=base)).get(
        "content", []
    )
    out: list[tuple] = []
    na = nb = 1
    for blk in content:
        if "a" in blk or "b" in blk:
            for ln in blk.get("a", []):
                out.append(("del", na, None, ln))
                na += 1
            for ln in blk.get("b", []):
                out.append(("add", None, nb, ln))
                nb += 1
        elif "ab" in blk:
            for ln in blk["ab"]:
                out.append(("ctx", na, nb, ln))
                na += 1
                nb += 1
        else:  # server-collapsed common lines
            n = blk.get("skip", 0)
            out.append(("gap", na, nb, n))
            na += n
            nb += n
    return out


def collapse_entries(entries: list, full: bool = False) -> tuple[list, list]:
    """Display lines [(kind, text)] + parallel (side, lineno) refs for highlighting.
    full=True shows the whole file; else CTX lines around each change + ⋮."""
    show = [False] * len(entries)
    for i, e in enumerate(entries):
        if e[0] in ("del", "add"):
            for j in range(max(0, i - CTX), min(len(entries), i + CTX + 1)):
                show[j] = True
        elif e[0] == "gap":
            show[i] = True
    lines: list = []
    refs: list = []
    hidden = 0

    def flush_hidden() -> None:
        """Close a collapsed run, saying how much it swallowed.

        A bare ⋮ is why a reviewer concluded an import was unused and said so on the
        change: the usage was 77 lines further down, outside the CTX window, and nothing
        on screen suggested there was more file — let alone which key shows it."""
        nonlocal hidden
        if hidden:
            lines.append(
                ("skip", f"⋮  {hidden} line{'s' if hidden != 1 else ''}  ·  f = full file")
            )
            refs.append(None)
            hidden = 0

    for i, (kind, a, b, code) in enumerate(entries):
        if kind == "gap":
            flush_hidden()
            n = code if isinstance(code, int) else 0
            lines.append(("skip", f"⋮  {n} line{'s' if n != 1 else ''} not sent by the server"))
            refs.append(None)
            continue
        if not full and not show[i]:
            hidden += 1
            continue
        flush_hidden()
        if kind == "del":
            lines.append(("del", f"-{a} {code}"))
            refs.append(("old", a))
        elif kind == "add":
            lines.append(("add", f"+{b} {code}"))
            refs.append(("new", b))
        else:
            lines.append(("ctx", f" {b} {code}"))
            refs.append(("new", b))
    flush_hidden()  # a file whose last change is followed by a long tail
    return lines, refs


def highlight_full(
    entries: list, path: str, keep: set | None = None
) -> tuple[dict[int, Text], dict[int, Text]]:
    """Highlight each side -> ({a_no: Text}, {b_no: Text}).
    keep=None lexes the whole file (full-file mode — state stays correct across
    collapsed regions); otherwise only the given (side, lineno) lines are lexed,
    which is what the collapsed diff actually shows (a handful of lines, not the
    whole 4000-line file — so it doesn't hog the GIL and block file navigation)."""
    # pass the code so the lexer can be disambiguated by content: many extensions
    # (.h/.hpp/.cc -> C/C++, .kt -> kotlin, …) don't resolve from the filename alone
    sample = "\n".join(e[3] for e in entries if e[0] != "gap" and len(e) > 3)
    try:
        lexer = Syntax.guess_lexer(path, code=sample or None)
    except Exception:
        lexer = "text"
    syn = Syntax("", lexer, theme=SYNTAX_THEME)

    def side(which: str, no_idx: int) -> dict:
        nos, codes = [], []
        for e in entries:
            if e[0] == "gap" or e[no_idx] is None:
                continue
            if which == "old" and e[0] == "add":
                continue
            if which == "new" and e[0] == "del":
                continue
            if keep is not None and (which, e[no_idx]) not in keep:
                continue
            nos.append(e[no_idx])
            codes.append(e[3])
        if not nos:
            return {}
        try:
            hl: list[Text] = list(syn.highlight("\n".join(codes)).split("\n"))
            for t in hl:
                t.style = ""  # theme bg would fight our tints
                from rich.text import Span

                t.spans = [
                    Span(
                        sp.start,
                        sp.end,
                        Style(
                            color=sp.style.color,
                            bold=sp.style.bold,
                            italic=sp.style.italic,
                            underline=sp.style.underline,
                        )
                        if isinstance(sp.style, Style)
                        else sp.style,
                    )
                    for sp in t.spans
                ]
        except Exception:
            hl = [Text(c) for c in codes]
        return {n: (hl[j] if j < len(hl) else Text("")) for j, n in enumerate(nos)}

    return side("old", 1), side("new", 2)


DIFF_GUTTER = re.compile(r"([ +-]\d+ )(.*)$")
_DIFF_TH = CFG.get("theme", {})
_ADD_BG = str(_DIFF_TH.get("add_bg", "#10311e"))  # subtle green/red line tints
_DEL_BG = str(_DIFF_TH.get("del_bg", "#311414"))
ADD_WORD = str(_DIFF_TH.get("add_word", "#1f6b38"))  # brighter tints for changed words
DEL_WORD = str(_DIFF_TH.get("del_word", "#6b1f1f"))


def word_ranges(a: str, b: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Char ranges that differ between two similar lines (token/word-level diff).
    Returns ([(s,e)…] in a, [(s,e)…] in b); empty if the lines are too dissimilar."""
    import difflib

    ta = re.findall(r"\w+|\s+|.", a)  # words, whitespace runs, or single symbols
    tb = re.findall(r"\w+|\s+|.", b)
    sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
    if sm.ratio() < 0.3:  # full rewrite -> emphasising everything is noise
        return [], []
    oa, p = [], 0
    for t in ta:
        oa.append(p)
        p += len(t)
    oa.append(p)
    ob, p = [], 0
    for t in tb:
        ob.append(p)
        p += len(t)
    ob.append(p)
    da, db = [], []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            da.append((oa[i1], oa[i2]))
        if j2 > j1:
            db.append((ob[j1], ob[j2]))
    return da, db


SYNTAX_THEME = str(UI.get("syntax_theme", "monokai"))


def assemble_diff_line(ln: tuple, code_hl: Text | None) -> Text:
    """One diff line: colored gutter + pre-highlighted code + add/del bg tint."""
    kind, text = ln
    if kind == "skip":
        return Text(text, style="dim")
    m = DIFF_GUTTER.match(text)
    if not m:
        return Text(text, style={"add": "green", "del": "red"}.get(kind, ""))
    gutter, code = m.group(1), m.group(2)
    line = Text(gutter, style={"add": "green", "del": "red", "ctx": "grey50"}.get(kind, ""))
    if code:
        line.append_text(code_hl.copy() if code_hl is not None else Text(code))
    bg = {"add": _ADD_BG, "del": _DEL_BG}.get(kind)
    if bg:
        line.stylize(f"on {bg}")
    return line


def side_by_side(lines: list) -> list:
    """Convert unified [(kind,text)] to rows of (left, right) for a split view.
    left = old (del/ctx/skip), right = new (add/ctx/skip); changes are zipped."""
    from itertools import zip_longest

    rows: list = []
    dels: list = []
    adds: list = []

    def flush() -> None:
        rows.extend(zip_longest(dels, adds))
        dels.clear()
        adds.clear()

    for ln in lines:
        if ln[0] == "del":
            dels.append(ln)  # keep the original tuples: the highlight map
        elif ln[0] == "add":  # is keyed by their identity
            adds.append(ln)
        else:  # ctx / skip appear on both sides
            flush()
            rows.append((ln, ln))
    flush()
    return rows
