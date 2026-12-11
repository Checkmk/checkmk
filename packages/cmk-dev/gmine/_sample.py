# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The sample data GMINE_FAKE=1 runs on (and the tests build on): changes, comments and extras."""

from __future__ import annotations

FAKE_LOCKED: set[str] = set()  # tests can populate this to exercise the lock banner
EXTRAS_FAKE = {
    138557: {
        "unres": 2,
        "unres_mine": 1,
        "state": "ready",
        "owner": "ok",
        "conflict": True,
        "mcv": "SATISFIED",
        "needs_mcv": False,
        "attention": True,
        "attn_users": {"logan.connolly", "Logan Connolly"},
        "drafts": True,
    },
    141418: {
        "unres": 0,
        "state": "WIP",
        "owner": "no",
        "conflict": False,
        "mcv": None,
        "needs_mcv": False,
        "attention": False,
        "attn_users": set(),
        "drafts": False,
        "ccs": {"logan.connolly", "Logan Connolly"},
    },
}


FAKE_CHANGES = [
    {
        "number": 138557,
        "subject": "feat(gui): drop main iframe",
        "project": "check_mk",
        "branch": "master",
        "owner": {"username": "benjamin.knapp"},
        "id": "Iabc",
        "commitMessage": "feat(gui): drop main iframe\n\nLong body explaining the change.\n\nCMK-12345\nChange-Id: Iabc",
        "allReviewers": [
            {"username": "benjamin.knapp", "name": "Benjamin Knapp"},
            {"username": "jenkins", "name": "Jenkins"},
            {"username": "logan.connolly", "name": "Logan Connolly"},
        ],
        # PS3 addressed Logan's comments, so Gerrit dropped his PS2 +2 — the sample's
        # carried-over-vote case: the Reviewers column chips it dim as ⟲+2.
        "currentPatchSet": {
            "number": 3,
            "approvals": [
                {
                    "type": "Medium-Chain-Verified",
                    "value": "1",
                    "by": {"username": "jenkins", "name": "Jenkins"},
                },
                {
                    "type": "Verified",
                    "value": "1",
                    "by": {"username": "jenkins", "name": "Jenkins"},
                },
            ],
            "files": [{"file": "cmk/gui/main.py", "type": "MODIFIED"}],
        },
        "comments": [
            {
                "reviewer": {"username": "logan.connolly", "name": "Logan Connolly"},
                "message": "Patch Set 2: Code-Review+2\n\nlgtm once the nit is fixed",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 3: Verified+1\n\nhttps://ci/job/test-gerrit/100/ : SUCCESS",
            },
        ],
    },
    {
        "number": 141418,
        "subject": "test(gui_e2e): match old-site URL",
        "project": "check_mk",
        "branch": "master",
        "owner": {"username": "benjamin.knapp"},
        "id": "Idef",
        "dependsOn": [{"number": 138557}],
        "currentPatchSet": {
            "number": 5,
            "approvals": [{"type": "Verified", "value": "1"}],
            "files": [{"file": "tests/foo.py", "type": "MODIFIED"}],
        },
        "comments": [
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 5: Verified+1\n\nhttps://ci/job/test-gerrit/200/ : SUCCESS",
            },
            {
                "reviewer": {"username": "jenkins"},
                "message": "Patch Set 5:\n\nBuild Started https://ci/job/test-system-gui-pro/32/",
            },
            {
                "reviewer": {"username": "benjamin.knapp"},
                "message": "Patch Set 5:\n\n@gogootter fix the flaky selector",
            },
        ],
    },
    # the backport of 138557: cherry-picked to 2.5.0, so it carries the same Change-Id —
    # the sample's 🍒 row, and what `B` jumps from (see family_origin/backports_in).
    {
        "number": 141902,
        "subject": "feat(gui): drop main iframe",
        "project": "check_mk",
        "branch": "2.5.0",
        "owner": {"username": "benjamin.knapp"},
        "id": "Iabc",
        "commitMessage": "feat(gui): drop main iframe\n\nLong body explaining the change.\n\n"
        "CMK-12345\nChange-Id: Iabc",
        "currentPatchSet": {
            "number": 1,
            "approvals": [{"type": "Verified", "value": "1"}],
            "files": [{"file": "cmk/gui/main.py", "type": "MODIFIED"}],
        },
    },
]

FAKE_COMMENTS = {
    "cmk/gui/main.py": [
        {
            "id": "c1",
            "line": 12,
            "author": {"name": "Logan Connolly"},
            "message": "Why did you drop this guard?",
            "unresolved": True,
            "updated": "2026-06-01 10:00:00.000000000",
            "is_draft": False,
        },
        {
            "id": "c2",
            "line": 12,
            "in_reply_to": "c1",
            "author": {"name": "Benjamin Knapp"},
            "message": "It's handled upstream now.",
            "unresolved": True,
            "updated": "2026-06-01 11:00:00.000000000",
            "is_draft": False,
        },
        {
            "id": "c3",
            "line": 40,
            "author": {"name": "Logan Connolly"},
            "message": "nit: rename to `render`.",
            "unresolved": False,
            "updated": "2026-06-01 10:05:00.000000000",
            "is_draft": False,
        },
    ],
}
