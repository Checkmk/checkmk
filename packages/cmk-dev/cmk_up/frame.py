# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the Checkmk dev tools put into trickkiste's frame (`tool_frame`, `FramedApp`):
their version and where feedback goes"""

from trickkiste.tui_widgets import FeedbackWay, package_version

FEEDBACK_GERRIT = "https://review.lan.tribe29.com/plugins/gitiles/check_mk/"
FEEDBACK_SLACK_FRANS = "https://checkmk.slack.com/team/DS24Y5P5Z"


def tool_version(distribution: str, module_file: str = __file__) -> str:
    """What is running: the installed @distribution, or the file you are editing
    (@module_file, one of the distribution's modules)."""
    return package_version(distribution, module_file)


def feedback_ways(tool: str, source: str, docs: str = "") -> list[FeedbackWay]:
    """The ways every tool has: a Gerrit change for its @source (and @docs), Frans directly"""
    return [
        FeedbackWay(
            "A Gerrit change",
            f" for check_mk - the tool is {source}"
            + (f", the docs {docs}" if docs else "")
            + ", read packages/cmk-dev/AGENTS.md first",
            FEEDBACK_GERRIT,
        ),
        FeedbackWay("Frans directly", f" on Slack, about {tool}", FEEDBACK_SLACK_FRANS, "@Frans"),
    ]
