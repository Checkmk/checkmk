#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""What the GUI shows for each feature flag.

The stage of a feature in its lifecycle decides who sees its toggle in the
global settings:

* :class:`UnfinishedFeature` -- only developers, on development sites.
* :class:`ExperimentalFeature` -- every user.
* :class:`FallbackToPrevious` -- every user.
* :class:`DeprecatedFeature` -- every user.

Like every flag, a deprecated feature's flag is off by default, so a new site
doesn't get the feature. The update switches it on for existing sites.

Every flag carries the metadata that keeps it from rotting: a description and
the ticket tracking its removal. Responsibility for the removal follows that
ticket (assignee and component).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from cmk.flags.config import ConfigurableFlags, flag_names
from cmk.rulesets.v1 import Help, Title


@dataclass(frozen=True, kw_only=True)
class UnfinishedFeature:
    """Work in progress, for developers only.

    The description is plain text for developers and is not localized.
    """

    ticket: str
    description: str


@dataclass(frozen=True, kw_only=True)
class ExperimentalFeature:
    """Ready for users to try out.

    Every user sees the toggle, so title and help are localized.
    """

    ticket: str
    title: Title
    help: Help


@dataclass(frozen=True, kw_only=True)
class FallbackToPrevious:
    """Brings back the previous behavior, in case the new one misses something.

    When a feature becomes the default, it gets this new flag, off by default, and
    its own flag becomes the negation of it (see "Moving a feature on" in
    ``packages/cmk-flags/docs/arch-comp-feature-flags.rst``). Every user sees the
    toggle, so title and help are localized.
    """

    ticket: str
    title: Title
    help: Help


@dataclass(frozen=True, kw_only=True)
class DeprecatedFeature:
    """Kept for existing sites until it is removed.

    A new flag, off by default like every flag, so a new site doesn't get the
    feature. When an existing site is updated, the flag is switched on (see
    ``ConfigDomainFeatureFlags.update_declared_flags``). Every user sees the
    toggle, so title and help are localized.
    """

    ticket: str
    title: Title
    help: Help


Feature = UnfinishedFeature | ExperimentalFeature | FallbackToPrevious | DeprecatedFeature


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
    exp_prism_phase2: Feature = UnfinishedFeature(
        ticket="CMK-43003",
        description="Enable the phase II plugins of the Nutanix Prism v4 agent.",
    )


# Instantiating fails if a flag of ConfigurableFlags is not described.
FLAG_DESCRIPTIONS: Final = FlagDescriptions()


def features() -> Mapping[str, Feature]:
    return {name: getattr(FLAG_DESCRIPTIONS, name) for name in sorted(flag_names())}
