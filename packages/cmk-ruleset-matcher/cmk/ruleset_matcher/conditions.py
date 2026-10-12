#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from typing import Literal, TypedDict

# ServiceID is re-exported here for the callers that pass an identity to the matcher:
# it is the value a ServiceIDCondition names, and they have nowhere else to take it from.
from ._type_defs import ServiceID

__all__ = [
    "allow_host_label_conditions",
    "allow_label_conditions",
    "allow_service_id_conditions",
    "allow_service_label_conditions",
    "HostOrServiceConditionRegex",
    "HostOrServiceConditionsSimple",
    "HostOrServiceConditionsNegated",
    "HostOrServiceConditions",
    "ItemCondition",
    "ServiceID",
    "ServiceIDCondition",
    "ServiceIDConditionsSimple",
    "ServiceIDConditionsNegated",
    "ServiceIDConditions",
]

# TODO: These types call for a better name and a higher, common
#       abstraction such as an ABC.

HostOrServiceConditionRegex = TypedDict(
    "HostOrServiceConditionRegex",
    {"$regex": str},
)
type HostOrServiceConditionsSimple = list[HostOrServiceConditionRegex | str]
HostOrServiceConditionsNegated = TypedDict(
    "HostOrServiceConditionsNegated",
    {"$nor": HostOrServiceConditionsSimple},
)

type HostOrServiceConditions = HostOrServiceConditionsSimple | HostOrServiceConditionsNegated


def allow_label_conditions(rulespec_name: str) -> bool:
    return allow_host_label_conditions(rulespec_name) and allow_service_label_conditions(
        rulespec_name
    )


def allow_host_label_conditions(rulespec_name: str) -> bool:
    """Rulesets that influence the labels of hosts must not use host label conditions"""
    return rulespec_name not in [
        "host_label_rules",
    ]


def allow_service_label_conditions(rulespec_name: str) -> bool:
    """Rulesets that influence the labels of services must not use service label conditions"""
    return rulespec_name not in [
        "service_label_rules",
    ]


def allow_service_id_conditions(rulespec_name: str) -> bool:
    """Only rulesets that are matched with the service identity at hand may condition on it

    Everywhere else the identity is not passed to the matcher, so a rule carrying this
    condition would never match (see `ServiceIDCondition`).
    """
    return rulespec_name in [
        "ignored_services",
    ]


type ItemCondition = tuple[Literal["any"], None] | tuple[Literal["exact"], str]


class ServiceIDCondition(TypedDict):
    """One service identity a rule names, as a check plug-in and an item

    The item is one exact item, or "any item", which names every service the check
    plug-in creates.  There is no third selection for "the service without an item":
    a check plug-in gives every service it discovers an item or none of them, so
    naming the plug-in names exactly those services already.

    Unlike the description conditions these are matched exactly: a service either has
    an identity the rule names or it does not.

    Only the binary match consults them (`RulesetMatcher.get_service_bool_value`), which
    is what the rulesets naming identities use.  The entry points that merge or collect
    values pass no identity, so a rule carrying this condition never matches there.
    """

    check_plugin_name: str
    item: ItemCondition


type ServiceIDConditionsSimple = list[ServiceIDCondition]
ServiceIDConditionsNegated = TypedDict(
    "ServiceIDConditionsNegated",
    {"$nor": ServiceIDConditionsSimple},
)

type ServiceIDConditions = ServiceIDConditionsSimple | ServiceIDConditionsNegated
