#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The rulesets, their kinds and their names in two languages.

Reads the rulespec registry (what exists), not the rule files (what is
configured): cheap, and it covers rulesets nobody has used yet.

Every ruleset carries its English title. The title in the user's language is
added only when that language is not English, so a client can always match on
the English title and still show the user's own.
"""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus

from cmk.gui import i18n
from cmk.gui.openapi.utils import ProblemException
from cmk.gui.watolib.rulesets import may_edit_ruleset, visible_ruleset
from cmk.gui.watolib.rulespecs import get_rulegroup, Rulespec, rulespec_registry
from cmk.ruleset_matcher.definition import RuleGroupType

ENGLISH = "en"
GENERAL_KIND = "general"

KIND_OF_GROUP_TYPE: Mapping[RuleGroupType, str] = {
    RuleGroupType.CHECKGROUP_PARAMETERS: "service_parameters",
    RuleGroupType.STATIC_CHECKS: "enforced_services",
    RuleGroupType.DISCOVERY_PARAMETERS: "discovery",
    RuleGroupType.SPECIAL_AGENTS: "special_agents",
    RuleGroupType.ACTIVE_CHECKS: "active_checks",
    RuleGroupType.AGENT_CONFIG: "agent_config",
    RuleGroupType.EXTRA_HOST_CONF: "host_monitoring",
    RuleGroupType.EXTRA_SERVICE_CONF: "service_monitoring",
    RuleGroupType.NOTIFICATION_PARAMETERS: "notification_parameters",
    RuleGroupType.INV_PARAMETERS: "inventory",
    RuleGroupType.INV_EXPORTS: "inventory_exports",
    RuleGroupType.OTEL_COLLECTOR: "otel_collector",
}
_KIND_OF_PREFIX = {group_type.value: kind for group_type, kind in KIND_OF_GROUP_TYPE.items()}


def ruleset_kind(name: str) -> str:
    """What the ruleset is for, from the prefix of its name."""
    prefix, separator, _rest = name.partition(":")
    if not separator:
        return GENERAL_KIND
    return _KIND_OF_PREFIX.get(prefix, prefix)


@contextmanager
def language(lang: str, user_localizations: Mapping[str, Mapping[str, str]]) -> Iterator[None]:
    """Render titles in ``lang``; REST requests are unlocalized again afterwards."""
    i18n.localize(lang, user_localizations)
    try:
        yield
    finally:
        i18n.localize(ENGLISH, user_localizations)


@dataclass(frozen=True)
class Names:
    title: str
    group_title: str


@dataclass(frozen=True)
class NamedRulespec:
    rulespec: Rulespec
    english: Names
    local: Names | None  # None if the user's language is English


def _names(rulespec: Rulespec) -> Names:
    return Names(
        title=rulespec.title or rulespec.name,
        group_title=str(get_rulegroup(rulespec.group_name).title),
    )


def named(
    rulespecs: Sequence[Rulespec],
    lang: str,
    user_localizations: Mapping[str, Mapping[str, str]],
) -> list[NamedRulespec]:
    with language(ENGLISH, user_localizations):
        english = [_names(rulespec) for rulespec in rulespecs]
    if lang == ENGLISH:
        return [NamedRulespec(r, en, None) for r, en in zip(rulespecs, english, strict=True)]
    with language(lang, user_localizations):
        local = [_names(rulespec) for rulespec in rulespecs]
    return [NamedRulespec(r, en, loc) for r, en, loc in zip(rulespecs, english, local, strict=True)]


def rulespecs(*, include_deprecated: bool, kinds: frozenset[str] | None) -> list[Rulespec]:
    """The rulesets the user may edit in Setup, optionally only of some kinds."""
    return [
        rulespec_registry[name]
        for name in rulespec_registry.keys()  # noqa: SIM118 - a registry, not a dict
        if (include_deprecated or not rulespec_registry[name].is_deprecated)
        and (kinds is None or ruleset_kind(name) in kinds)
        and visible_ruleset(name)
        and may_edit_ruleset(name)
    ]


def editable_rulespec(name: str) -> Rulespec:
    if name not in rulespec_registry or not visible_ruleset(name):
        raise ProblemException(
            status=HTTPStatus.NOT_FOUND,
            title="Unknown ruleset",
            detail=f"The ruleset {name!r} does not exist.",
        )
    if not may_edit_ruleset(name):
        raise ProblemException(
            status=HTTPStatus.FORBIDDEN,
            title="Not permitted",
            detail=f"You are not permitted to edit rules of the ruleset {name!r}.",
        )
    return rulespec_registry[name]
