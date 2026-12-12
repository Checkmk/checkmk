# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
# TODO: typing debt imported with cmk-werk-zeug, burn it down
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

"""Rich renderables shared by the list and the screens: links, markdown, cells, chips."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from rich.markdown import Markdown
from rich.segment import Segment
from rich.style import Style
from rich.text import Text

from ._changes import ci_jobs, gated_cascade_state, gated_cascade_url, gerrit_url
from ._config import (
    AGE_RED,
    AGE_YELLOW,
    CFG,
    CRASH,
    GATED_JOB_MATCH,
    JIRA,
    TICKET,
    TICKET_RE,
    WERK,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from rich.console import Console, ConsoleOptions


# 'Crash-Group-ID: 4644' commit trailer -> the crash server's group view. Only the id
# becomes the link (the trailer key stays plain text), hence the inner `cgid` group.
_CRASH_KEY = r"(?i:Crash-Group-ID)"
CRASH_RE = re.compile(rf"{_CRASH_KEY}\s*:\s*(\d+)\b")
_LINK = re.compile(
    "|".join(
        p
        for p in (
            rf"(?P<ticket>\b{TICKET}\b)",
            r"(?P<werk>\b[Ww]erk\s*#?\d{4,6}\b)" if WERK else "",
            rf"(?P<crash>{_CRASH_KEY}\s*:\s*(?P<cgid>\d+)\b)" if CRASH else "",
        )
        if p
    )
)


def _ref(m: re.Match) -> tuple[str, str, str]:
    """Split one _LINK match into (plain prefix, link text, url).

    The link text is always a suffix of the match — for the crash trailer only the
    group id links, so `Crash-Group-ID: ` comes back as the un-linked prefix."""
    g = m.groupdict()
    if g.get("cgid"):
        return m.group(0)[: m.start("cgid") - m.start()], g["cgid"], f"{CRASH}{g['cgid']}"
    if g.get("ticket"):  # CMK-/SUP- ticket
        return "", g["ticket"], f"{JIRA}{g['ticket']}"
    tok = m.group(0)  # Werk #NNNN
    number = re.search(r"[0-9]+", tok)
    return "", tok, f"{WERK}{number.group(0) if number else tok}"


def linkify(s: str) -> Text:
    """Make CMK-/SUP- tickets (-> Jira), 'Werk #NNNN' (-> checkmk.com/werk) and the
    Crash-Group-ID trailer (-> crash server) clickable via a Textual @click action
    (terminal-independent)."""
    t = Text()
    i = 0
    lead = re.match(r"\d{4,6}\b", s)  # bare werk id at the very start of the subject
    if lead:
        wid = lead.group(0)
        t.append(
            wid,
            Style(color="cyan", underline=True, meta={"@click": f"app.open_url('{WERK}{wid}')"}),
        )
        i = lead.end()
    for m in _LINK.finditer(s, i):
        pre, tok, url = _ref(m)
        t.append(s[i : m.start()] + pre)
        t.append(
            tok, Style(color="cyan", underline=True, meta={"@click": f"app.open_url('{url}')"})
        )
        i = m.end()
    t.append(s[i:])
    return t


def copy_options(change: dict) -> list:
    """Clipboard menu entries for a change: (label, value) pairs.

    Shared by the list view and the diff view so `y` offers the same commit hash and
    links on both screens."""
    opts: list = []
    rev = change.get("currentPatchSet", {}).get("revision")
    if rev:
        opts.append(("Commit hash", rev))
    opts.append(("Gerrit link", gerrit_url(change["number"], change.get("project"))))
    msg = change.get("commitMessage") or change.get("subject", "")
    seen: set = set()
    for mt in TICKET_RE.finditer(msg):
        tk = mt.group(0)
        if tk not in seen:
            seen.add(tk)
            opts.append((f"Jira link · {tk}", JIRA + tk))
    if WERK:  # werk link(s): leading id + any "Werk #NNNN"
        werks = []
        lead = re.match(r"(\d{4,6})\b", msg)
        if lead:
            werks.append(lead.group(1))
        for mt in re.finditer(r"[Ww]erk\s*#?(\d{4,6})\b", msg):
            werks.append(mt.group(1))
        for w in dict.fromkeys(werks):  # dedupe, keep order
            opts.append((f"Werk link · {w}", WERK + w))
    if CRASH:  # crash group(s) from the Crash-Group-ID trailer
        for gid in dict.fromkeys(m.group(1) for m in CRASH_RE.finditer(msg)):
            opts.append((f"Crash group link · {gid}", CRASH + gid))
    jobs = ci_jobs(change)
    for job, info in jobs.items():
        opts.append((f"CI link · {job} ({info['state']})", info["url"]))
    cu = gated_cascade_url(change)  # cascade may live on an older patchset (post-rebase)
    if cu and not any(GATED_JOB_MATCH in job for job in jobs):
        opts.append((f"CI link · medium-chain ({gated_cascade_state(change)})", cu))
    return opts


def commit_md_source(msg: str) -> str:
    """Commit message with CMK-/SUP- tickets, Werk #NNNN and the Crash-Group-ID trailer
    turned into markdown links.
    Single line breaks become markdown hard breaks (trailing 2 spaces) so the commit's
    own wrapping is preserved — otherwise trailers (Change-Id, ticket refs) collapse
    onto one line."""

    def repl(m: re.Match[str]) -> str:
        pre, tok, url = _ref(m)
        return f"{pre}[{tok}]({url})"

    linked = _LINK.sub(repl, msg or "")
    if WERK:  # Checkmk convention: the subject starts with the bare werk id
        linked = re.sub(
            r"^(\d{4,6})\b", lambda m: f"[{m.group(1)}]({WERK}{m.group(1)})", linked, count=1
        )
    return "\n".join(ln if not ln.strip() else ln + "  " for ln in linked.split("\n"))


class ClickableMarkdown:
    """Rich Markdown whose links are also clickable inside the Textual app: it re-emits
    Markdown's segments, adding a Textual @click action to any segment carrying a link
    href. Markdown links normally rely on terminal OSC-8, which the app's mouse capture
    swallows; the @click meta makes them clickable with a plain click, terminal-independent
    — while keeping full markdown rendering."""

    def __init__(self, markup: str) -> None:
        self._md = Markdown(markup or "")

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> Iterator[Segment]:
        for seg in console.render(self._md, options):
            st = seg.style
            if st is not None and st.link:
                st = st + Style(meta={"@click": f"app.open_url({st.link!r})"})
                yield Segment(seg.text, st, seg.control)
            else:
                yield seg


_MENTION = re.compile(r"(?<![\w.`])@([\w.-]+@[\w.-]+\.\w+|[\w.-]+)")


def mention_md(msg: str) -> str:
    """Wrap @mentions in inline-code so they render highlighted in Markdown."""
    return _MENTION.sub(lambda m: f"`@{m.group(1)}`", msg or "")


# Rich Markdown only sets a clickable link style on explicit [text](url) syntax, NOT on
# bare URLs — but Gerrit comments almost always paste bare URLs. Wrapping them in <…>
# (CommonMark autolinks) makes Markdown render them as links, which ClickableMarkdown then
# makes clickable. The alternation protects code spans, existing links and existing
# autolinks so we never double-wrap or rewrite inside code. Note: a bare URL stops at the
# first ')' so a parenthesised "(see https://x)" doesn't swallow the closing paren —
# the rare URL that itself contains ')' is the trade-off, but Gerrit/crash URLs don't.
_LINKIFY = re.compile(
    r"(?P<fence>```.*?```|~~~.*?~~~)"  # fenced code block
    r"|(?P<code>`[^`]*`)"  # inline code span
    r"|(?P<auto><[^>\s]+>)"  # already an autolink / tag
    r"|(?P<mdlink>\]\([^)]*\))"  # target of an existing [text](url) link
    r"|(?P<url>https?://[^\s<>)\]}\"'`]+)",  # bare URL to wrap
    re.DOTALL,
)


def linkify_md(msg: str) -> str:
    """Wrap bare http(s) URLs in <…> so Markdown renders them as clickable links."""

    def repl(m: re.Match) -> str:
        if m.lastgroup != "url":
            return m.group(0)  # protected span — leave untouched
        url, trail = m.group("url"), ""
        while url and url[-1] in ".,;:!?":  # don't eat sentence punctuation
            url, trail = url[:-1], url[-1] + trail
        return f"<{url}>{trail}"

    return _LINKIFY.sub(repl, msg or "")


def age_cell(ch: dict) -> Text:
    """Relative time since last update, reddening as it gets stale."""
    ts = ch.get("lastUpdated")
    if not ts:
        return Text("")
    d = max(0, int(time.time()) - int(ts))
    if d < 3600:
        s = f"{d // 60}m"
    elif d < 86400:
        s = f"{d // 3600}h"
    else:
        s = f"{d // 86400}d"
    style = (
        "dim"
        if d < 86400
        else ""
        if d < AGE_YELLOW * 86400
        else "yellow"
        if d < AGE_RED * 86400
        else "red"
    )
    return Text(s, style=style, justify="right")


def short_topic(topic: str) -> str:
    # sandbox/<user>/<base-branch>/<name> -> <name> (user+branch already shown)
    return re.sub(r"^sandbox/[^/]+/[^/]+/", "", topic or "")


# Chip backgrounds indexed by alt = (row_index % 2): even rows (0,2,..) get a
# subtly darker shade to match Textual's zebra (it darkens even rows); odd rows
# keep the base color. Kept gentle so the stripe is "a bit less".
_TH = CFG.get("theme", {})


def _chip(key: str, default: tuple) -> tuple:
    v = _TH.get(key)
    if isinstance(v, list) and len(v) == 2:
        return (str(v[0]), str(v[1]))
    if isinstance(v, str):
        return (v, v)
    return default


CHIP_POS = _chip("chip_pos", ("#1aa01a", "green"))
CHIP_NEG = _chip("chip_neg", ("#790000", "red"))
CHIP_ZERO = _chip("chip_zero", ("#3f3f3f", "grey37"))
CHIP_WIP = _chip("chip_wip", ("#797900", "yellow"))
CHIP_GATE = _chip("chip_gate", ("#1a95a5", "cyan"))  # ready but waiting on a medium-chain run


def vote_cell(val: int, alt: bool = False) -> Text:
    inner = "0" if val == 0 else f"{val:+d}"
    txt = f" {inner:>2} "
    if val > 0:
        return Text(txt, style=f"black on {CHIP_POS[alt]}")
    if val < 0:
        return Text(txt, style=f"white on {CHIP_NEG[alt]}")
    return Text(txt, style=f"white on {CHIP_ZERO[alt]}")


CI_LABEL = {
    "test-gerrit": "cv",
    "test-gerrit-crash-reporting": "cv",
    "test-system-gui-pro": "e2e",
    "test-system-gui-crawl": "cwl",
    "test-system-gui-crawl-xss": "xss",
}
CI_LABEL.update({str(k): str(v) for k, v in CFG.get("ci_labels", {}).items()})
_CI_GLYPH = {"ok": ("✓", "green"), "fail": ("✗", "red"), "run": ("●", "yellow")}
# Longest first: nearly every job is now `test-system-*`, so trimming only "test-"
# would collapse them all to the same "syst" chip.
_CI_TRIM = ("test-system-", "test-", "trigger-", "winagt-")


def ci_chip_label(job: str) -> str:
    """Short chip label for an unlisted CI job — trim the boilerplate prefix."""
    for pre in _CI_TRIM:
        if job.startswith(pre):
            job = job[len(pre) :]
            break
    return job[:4].rstrip("-") or "?"


def ci_chips(change: dict) -> Text:
    """One colored chip per CI job, e.g. 'cv✓ e2e●'."""
    t = Text()
    jobs = ci_jobs(change)
    for i, (job, info) in enumerate(jobs.items()):
        lbl = CI_LABEL.get(job) or ("mc" if GATED_JOB_MATCH in job else ci_chip_label(job))
        glyph, color = _CI_GLYPH[info["state"]]
        if i:
            t.append(" ")
        t.append(f"{lbl}{glyph}", style=color)
    # The cascade rebases mid-run and posts nothing on the new patchset, so its chip is
    # missing from the per-patchset jobs above — add it from the cross-patchset state.
    cs = gated_cascade_state(change)
    if cs and not any(GATED_JOB_MATCH in j for j in jobs):
        glyph, color = _CI_GLYPH[cs]
        if t.plain:
            t.append(" ")
        t.append(f"mc{glyph}", style=color)
    return t
