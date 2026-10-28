#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from functools import partial

from cmk.ccc.user import UserId
from cmk.gui.main_menu import MainMenuRegistry
from cmk.gui.main_menu_match_items import MatchItemGeneratorMainMenu
from cmk.gui.openapi.framework.registry import VersionedEndpointRegistry
from cmk.gui.openapi.restful_objects.endpoint_family import EndpointFamilyRegistry
from cmk.gui.search.matchers import MatchItemGeneratorRegistry
from cmk.gui.search.permissions import (
    search_permissions_handler_registry,
    SearchPermissionsHandlerFactory,
)
from cmk.gui.watolib.user_element_kinds import (
    ElementKind,
    is_published,
    UserElementKindProvider,
    UserElementKindProviderRegistry,
)
from cmk.shared_typing.unified_search import ProviderName

from ._core import (
    _customize_menu_topics,
    all_page_types,
    BuiltinPagetypeTopicRegistry,
    CustomizePermissionsHandler,
    declare,
    InstanceId,
    Overridable,
    OverridableConfig,
    PagetypeTopics,
)
from ._core import register as _register_core
from ._openapi._registration import register as register_openapi_endpoints


def register(
    main_menu_registry: MainMenuRegistry,
    builtin_pagetype_topic_registry: BuiltinPagetypeTopicRegistry,
    versioned_endpoint_registry: VersionedEndpointRegistry,
    endpoint_family_registry: EndpointFamilyRegistry,
    match_item_generator_registry: MatchItemGeneratorRegistry,
    user_element_kind_provider_registry: UserElementKindProviderRegistry,
) -> None:
    _register_core(main_menu_registry, builtin_pagetype_topic_registry)
    match_item_generator_registry.register(
        MatchItemGeneratorMainMenu(
            "customize",
            provider="customize",
            topic_generator=_customize_menu_topics,
        )
    )
    search_permissions_handler_registry.register(
        SearchPermissionsHandlerFactory(
            provider=ProviderName.customize,
            build=CustomizePermissionsHandler.build,
        )
    )
    declare(PagetypeTopics)
    user_element_kind_provider_registry.register(
        UserElementKindProvider(ident="pagetypes", kinds=_user_element_kinds)
    )
    register_openapi_endpoints(
        endpoint_family_registry=endpoint_family_registry,
        versioned_endpoint_registry=versioned_endpoint_registry,
    )


def _user_element_kinds() -> Iterator[ElementKind]:
    for type_name, page_type in all_page_types().items():
        # Page types store their instances in user_<type name>s.mk.
        yield ElementKind(
            name=f"{type_name}s",
            title=str(page_type.phrase("title_plural")),
            category="pagetype",
            type_name=type_name,
            permission_section=type_name,
            ids=partial(_page_ids, page_type),
        )


def _page_ids(page_type: type[Overridable[OverridableConfig]]) -> set[InstanceId]:
    return {(UserId.builtin(), name) for name in page_type.builtin_pages()} | {
        instance_id for instance_id, page in page_type.load_raw().items() if is_published(page)
    }
