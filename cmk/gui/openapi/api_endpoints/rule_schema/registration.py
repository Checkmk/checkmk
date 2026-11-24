#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.gui.openapi.framework.registry import VersionedEndpointRegistry
from cmk.gui.openapi.restful_objects.endpoint_family import EndpointFamilyRegistry

from ._family import RULE_SCHEMA_FAMILY
from .convert_rule_value import ENDPOINT_CONVERT_RULE_VALUE
from .list_rule_schemas import ENDPOINT_LIST_RULE_SCHEMAS
from .show_rule_schema import ENDPOINT_SHOW_RULE_SCHEMA
from .validate_rule_value import ENDPOINT_VALIDATE_RULE_VALUE


def register(
    versioned_endpoint_registry: VersionedEndpointRegistry,
    endpoint_family_registry: EndpointFamilyRegistry,
) -> None:
    endpoint_family_registry.register(RULE_SCHEMA_FAMILY)
    versioned_endpoint_registry.register(ENDPOINT_LIST_RULE_SCHEMAS)
    versioned_endpoint_registry.register(ENDPOINT_SHOW_RULE_SCHEMA)
    versioned_endpoint_registry.register(ENDPOINT_CONVERT_RULE_VALUE)
    versioned_endpoint_registry.register(ENDPOINT_VALIDATE_RULE_VALUE)
