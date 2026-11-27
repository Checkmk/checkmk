#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the GUI shows for each experimental flag.

Every flag carries the metadata that keeps it from rotting: a description and
the ticket tracking its removal. Responsibility for the removal follows that
ticket (assignee and component).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from cmk.flags.config import ConfigurableFlags, flag_names


@dataclass(frozen=True, kw_only=True)
class UnfinishedFeature:
    """Work in progress, for developers only.

    The description is plain text for developers and is not localized.
    """

    ticket: str
    description: str


# More lifecycle stages (experimental, deprecated, ...) will follow.
Feature = UnfinishedFeature


class FlagDescriptions(ConfigurableFlags[Feature]):
    exp_ai_assistant: Feature = UnfinishedFeature(
        ticket="CMK-39016",
        description=(
            "Show the settings for Checkmk's AI assistant, starting with the "
            "toggle for the AI control plane, the site-side daemon that hosts "
            "LLM-backed agents. More AI assistant UI features will land behind "
            "this same gate."
        ),
    )


# Instantiating fails if a flag of ConfigurableFlags is not described.
FLAG_DESCRIPTIONS: Final = FlagDescriptions()


def features() -> Mapping[str, Feature]:
    return {name: getattr(FLAG_DESCRIPTIONS, name) for name in sorted(flag_names())}
