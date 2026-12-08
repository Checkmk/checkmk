#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.pagetypes import OverridableInstances, PagetypeTopics
from cmk.gui.permissions import permission_registry
from cmk.gui.session import UserContext
from cmk.gui.utils.roles import UserPermissions


def _save_topics(owner: UserId, *names: str, public: bool = False) -> None:
    instances: OverridableInstances[PagetypeTopics] = OverridableInstances()
    for name in names:
        instances.add_page(
            PagetypeTopics.deserialize(
                {
                    "name": name,
                    "title": f"Topic {name}",
                    "description": "",
                    "owner": owner,
                    "public": public,
                    "hidden": False,
                    "icon_name": "my_icon",
                    "sort_index": 99,
                    "max_entries": 10,
                    "hide": False,
                }
            )
        )
    PagetypeTopics.save_user_instances(instances, UserPermissions({}, {}, {}, []), owner=owner)


def _overview_for(
    viewer: UserId, config: Config
) -> tuple[PagetypeTopics | None, list[PagetypeTopics]]:
    """The topic "overview" the viewer gets by name, and the ones listed under that name"""
    user_permissions = UserPermissions.from_config(config, permission_registry)
    # Whether a page is published to the viewer and whether they may see it is
    # read from the logged-in user, which needs the request context.
    with UserContext(viewer, user_permissions):
        instances = PagetypeTopics.load(user_permissions)
        found = instances.find_page("overview", user_permissions)
        listed = [page for page in instances.pages(user_permissions) if page.name() == "overview"]
    return found, listed


def _owners_of_overview_for(viewer: UserId, config: Config) -> tuple[UserId, UserId]:
    """The owners of the topic "overview" the viewer gets by name and in the list"""
    found, listed = _overview_for(viewer, config)
    assert found is not None and len(listed) == 1
    return found.owner(), listed[0].owner()


@pytest.mark.usefixtures("request_context")
def test_a_page_another_user_publishes_does_not_shadow_the_builtin_page(
    load_config: Config,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
) -> None:
    _save_topics(with_user[0], "overview", public=True)

    assert _owners_of_overview_for(with_admin[0], load_config) == (
        UserId.builtin(),
        UserId.builtin(),
    )


@pytest.mark.usefixtures("request_context")
def test_a_page_published_by_a_user_who_may_modify_builtin_pages_replaces_the_builtin_page(
    load_config: Config,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
) -> None:
    _save_topics(with_admin[0], "overview", public=True)

    assert _owners_of_overview_for(with_user[0], load_config) == (with_admin[0], with_admin[0])


@pytest.mark.usefixtures("request_context")
def test_a_builtin_page_the_role_may_not_see_is_neither_found_nor_listed(
    load_config: Config,
    with_user: tuple[UserId, str],
) -> None:
    load_config.roles["user"]["permissions"]["pagetype_topic.overview"] = False

    assert _overview_for(with_user[0], load_config) == (None, [])
