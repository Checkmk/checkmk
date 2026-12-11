# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Moving the Jira tickets a submitted change names."""

from __future__ import annotations

from ._changes import gerrit_url
from ._config import (
    JIRA_ACCEPT_COMMENT,
    JIRA_ACCEPT_STATUS,
    JIRA_ACCEPT_VIA,
    JIRA_CLOSE_COMMENT,
    JIRA_CLOSE_PROJECTS,
    JIRA_CLOSE_RESOLUTION,
    JIRA_CLOSE_STATUS,
    TICKET_RE,
)
from ._net import NET


def jira_tickets(msg: str) -> list[str]:
    """Closable ticket ids in a commit message, in order, deduped — the ones whose
    prefix is in jira_close_projects."""
    out: list[str] = []
    for m in TICKET_RE.finditer(msg or ""):
        tk = m.group(0).upper()
        if tk.split("-")[0] in JIRA_CLOSE_PROJECTS and tk not in out:
            out.append(tk)
    return out


def jira_comment(
    num: int, subject: str, template: str = "", reporter: str = "", project: str | None = None
) -> str:
    """The comment left on the ticket. Placeholders are substituted by hand rather
    than with str.format: a commit subject containing braces would blow format up.

    `{reporter}` becomes a `[~name]` mention, or nothing at all when the ticket has no
    reporter — the trailing space goes with it, so the sentence still reads right."""
    mention = f"[~{reporter}]" if reporter else ""
    out = (
        (template or JIRA_CLOSE_COMMENT)
        .replace("{url}", gerrit_url(num, project))
        .replace("{num}", str(num))
        .replace("{subject}", subject or "")
    )
    return (
        out.replace("{reporter}", mention)
        if mention
        else out.replace("{reporter} ", "").replace("{reporter}", "")
    )


def jira_move_plan(action: str) -> tuple[str, str, str, str]:
    """(target status, resolution, comment template, via status) for one answer of the
    modal.

    Pure, and the single place the two moves differ: In Acceptance carries no
    resolution (the ticket is not finished by it), posts the comment that pings the
    reporter and may detour through jira_accept_via, while anything else is the plain
    resolve."""
    if action == "accept":
        return JIRA_ACCEPT_STATUS, "", JIRA_ACCEPT_COMMENT, JIRA_ACCEPT_VIA
    return JIRA_CLOSE_STATUS, JIRA_CLOSE_RESOLUTION, JIRA_CLOSE_COMMENT, ""


async def jira_status(key: str) -> tuple[str, str, str]:
    """(status name, summary, reporter username) of one ticket — what the modal shows,
    how an already-closed ticket is skipped instead of asked about, and who the
    In-Acceptance comment mentions.

    The reporter rides along on the GET the modal already makes, so mentioning them
    costs no extra request. `name` is the Jira Server username `[~…]` wants; `key` is
    its older spelling, kept as the fallback."""

    status = await (await NET.jira()).status(key)
    return status.status, status.summary, status.reporter


async def jira_transition_issue(
    key: str, comment: str, status: str = "", resolution: str = "", via: str = ""
) -> None:
    """Move one ticket to `status` (default: jira_close_status), carrying the comment on
    the same transition (one request, and no half-done state where the comment lands but
    the transition doesn't).

    The transition is looked up by target status, never by id: ids are workflow-local
    (41 here) and would silently mean something else under another issue type's
    workflow. `resolution` is mandatory on Checkmk's close transition, so it is sent
    whenever the caller wants one *and* the transition declares the field — the
    In-Acceptance move passes none, since the ticket is not resolved by it.

    `via` is the detour for a workflow with no direct edge: Checkmk's has none from On
    Hold to In Acceptance, so when the direct move finds no transition the ticket is
    first moved to `via` (In Progress) without a comment, then on to `status` with it.
    The detour is only taken on that miss, so the usual move still costs one GET and
    one POST."""
    target = status or JIRA_CLOSE_STATUS
    jira = await NET.jira()
    try:
        await jira.transition_to(key, target, comment=comment, resolution=resolution)
    except LookupError:
        if not via:
            raise RuntimeError(f"no transition to '{target}' from its current status") from None
    else:
        return
    try:
        await jira.transition_to(key, via)
    except LookupError:
        raise RuntimeError(
            f"no transition to '{target}' or '{via}' from its current status"
        ) from None
    try:
        await jira.transition_to(key, target, comment=comment, resolution=resolution)
    except LookupError:
        raise RuntimeError(f"moved to '{via}', but no transition on to '{target}'") from None
