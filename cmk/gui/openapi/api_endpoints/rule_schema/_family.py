#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.openapi.restful_objects.endpoint_family import EndpointFamily

RULE_SCHEMA_FAMILY = EndpointFamily(
    name="Rule schemas",
    description=(
        "The value a rule of a ruleset takes, described for API clients. The rules "
        "endpoints take a rule's value as `value_raw`, a Python literal; these "
        "endpoints list the rulesets, describe a ruleset's value with the form the GUI "
        "renders, turn a value entered in that form into `value_raw`, and check a "
        "`value_raw` without creating a rule."
    ),
    doc_group="Setup",
)
