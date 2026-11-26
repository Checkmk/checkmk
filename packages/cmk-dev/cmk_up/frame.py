# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
"""What cmk-werk-zeug's tools put into trickkiste's frame (`tool_frame`, `FramedApp`):
their version and where feedback goes"""

from trickkiste.tui_widgets import FeedbackWay, package_version

FEEDBACK_GERRIT = "https://review.lan.tribe29.com/plugins/gitiles/cmk-werk-zeug/"
FEEDBACK_SLACK_FRANS = "https://checkmk.slack.com/team/DS24Y5P5Z"


def tool_version() -> str:
    """What is running: the installed package, or the file you are editing."""
    return package_version("cmk-werk-zeug", __file__)


def feedback_ways(tool: str, source: str, docs: str = "") -> list[FeedbackWay]:
    """The ways every tool has: a Gerrit change for its @source (and @docs), Frans directly"""
    return [
        FeedbackWay(
            "A Gerrit change",
            f" for cmk-werk-zeug - the tool is {source}"
            + (f", the docs {docs}" if docs else "")
            + ", read AGENTS.md first",
            FEEDBACK_GERRIT,
        ),
        FeedbackWay("Frans directly", f" on Slack, about {tool}", FEEDBACK_SLACK_FRANS, "@Frans"),
    ]
