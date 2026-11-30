#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.i18n import _
from cmk.gui.plugins.wato.utils import (
    HostRulespec,
    rulespec_registry,
    RulespecGroupCheckParametersDiscovery,
)
from cmk.gui.valuespec import Dictionary, ListOf, TextInput, Tuple
from cmk.ruleset_matcher.definition import RuleGroup


def _valuespec_discovery_rules_vnx_quotas() -> Dictionary:
    return Dictionary(
        title=_("VNX quotas and file systems discovery"),
        elements=[
            (
                "dms_names",
                ListOf(
                    valuespec=Tuple(
                        elements=[
                            TextInput(title=_("Exact RWVDMS name or regex")),
                            TextInput(title=_("Substitution")),
                        ]
                    ),
                    title=_("Map RWVDMS names"),
                    help=_(
                        "Here, you are able to substitute the RWVDMS name. Either you "
                        "determine an exact name and the related subsitution or you "
                        "enter a regex beginning with '~'. The regexes must include "
                        "groups marked by '(...)' which will be substituted."
                    ),
                ),
            ),
            (
                "mp_names",
                ListOf(
                    valuespec=Tuple(
                        elements=[
                            TextInput(title=_("Exact mount point name or regex")),
                            TextInput(title=_("Substitution")),
                        ]
                    ),
                    title=_("Map mount point names"),
                    help=_(
                        "Here, you are able to substitute the file system name. Either you determine an exact name and the related substitution or you enter a regex beginning with '~'. The regexes must include groups marked by '(...)' which will be substituted."
                    ),
                ),
            ),
        ],
        optional_keys=[],
    )


rulespec_registry.register(
    HostRulespec(
        group=RulespecGroupCheckParametersDiscovery,
        match_type="dict",
        name=RuleGroup.DiscoveryParameters("discovery_rules_vnx_quotas"),
        valuespec=_valuespec_discovery_rules_vnx_quotas,
        is_deprecated=True,
    )
)
