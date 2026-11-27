#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import dataclasses
from collections.abc import Sequence
from typing import TypeIs

import pytest

from cmk.ccc.user import UserId
from cmk.gui.config import Config
from cmk.gui.dashboard.api import (
    EffectiveLink,
    ExplicitWidgetContent,
    resolve_widget,
    SavedWidgetContent,
    view_link,
)
from cmk.gui.dashboard.api.model.context_filters import (
    AggregateHostContextFilter,
    HostStateContextFilter,
)
from cmk.gui.dashboard.api.model.contextual_link import (
    ContextualLink,
    ContextualLinkCustom,
    ContextualLinkDefault,
    ContextualLinkInherited,
    ContextualLinkNone,
    ContextualLinkSpec,
    VisualLocation,
)
from cmk.gui.dashboard.api.model.widget_content._base import BaseWidgetContent
from cmk.gui.dashboard.api.model.widget_content.stats import EventStatsContent, HostStatsContent
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from tests.unit.cmk.gui.helpers.dashboard_widget_resolution_test_helper import (
    api_context,
    dashboard_token,
    dashboard_widget,
    impersonating,
    WIDGET_ID,
)

_BUILT_IN = EffectiveLink(
    title="All hosts",
    location=VisualLocation(type="views", name="searchhost"),
    include_context=True,
    include_time_range=False,
    show_filter_form=True,
    show_filters_and_time_range=False,
)

_SEARCHHOST = VisualLocation(type="views", name="searchhost")
_INHERITED = ContextualLinkInherited(
    type="inherited",
    location=_SEARCHHOST,
    include_context=False,
    include_time_range=True,
    show_filter_form=False,
    show_filters_and_time_range=True,
)
_DOWN_HOSTS = ContextualLink[AggregateHostContextFilter](
    description="Down hosts",
    location=_SEARCHHOST,
    filters=[HostStateContextFilter(filter_id="hoststate")],
    include_context=True,
    include_time_range=False,
    show_filter_form=False,
)


def _is_stats(content: BaseWidgetContent) -> TypeIs[HostStatsContent | EventStatsContent]:
    return isinstance(content, (HostStatsContent, EventStatsContent))


def _linked(
    contextual_link: ContextualLinkSpec[AggregateHostContextFilter],
) -> HostStatsContent:
    return HostStatsContent(type="host_stats", contextual_link=contextual_link)


def _links(
    content: HostStatsContent | EventStatsContent, user_permissions: UserPermissions | None = None
) -> Sequence[EffectiveLink]:
    source = ExplicitWidgetContent(type="explicit", content=content, context={})
    with resolve_widget(
        api_context(None, user_permissions), source, _is_stats, lambda _content, _context: _BUILT_IN
    ) as widget:
        return widget.links


@pytest.fixture(name="admin_permissions")
def fixture_admin_permissions(load_config: Config, with_admin_login: UserId) -> UserPermissions:
    return UserPermissions(load_config.roles, all_permissions(), {with_admin_login: ["admin"]}, [])


@pytest.mark.usefixtures("load_config", "request_context")
def test_a_content_without_a_link_field_resolves_the_built_in_link() -> None:
    assert _links(EventStatsContent(type="event_stats")) == [_BUILT_IN]


@pytest.mark.usefixtures("load_config", "request_context")
def test_default_resolves_the_built_in_link() -> None:
    assert _links(_linked(ContextualLinkDefault(type="default"))) == [_BUILT_IN]


@pytest.mark.usefixtures("load_config", "request_context")
def test_none_resolves_no_link() -> None:
    assert _links(_linked(ContextualLinkNone(type="none"))) == []


def test_inherited_resolves_one_link_with_its_flags(admin_permissions: UserPermissions) -> None:
    [link] = _links(_linked(_INHERITED), admin_permissions)

    assert link.location == _SEARCHHOST
    assert (link.include_context, link.include_time_range, link.show_filter_form) == (
        False,
        True,
        False,
    )


def test_an_inherited_link_hides_its_filters_and_time_range(
    admin_permissions: UserPermissions,
) -> None:
    [link] = _links(
        _linked(dataclasses.replace(_INHERITED, show_filters_and_time_range=False)),
        admin_permissions,
    )

    assert link.show_filters_and_time_range is False


def test_a_custom_link_hides_the_filters_and_time_range_of_each_entry(
    admin_permissions: UserPermissions,
) -> None:
    links = _links(
        _linked(
            ContextualLinkCustom(
                type="custom",
                links=[_DOWN_HOSTS, _DOWN_HOSTS],
                show_filters_and_time_range=False,
            )
        ),
        admin_permissions,
    )

    assert [link.show_filters_and_time_range for link in links] == [False, False]


def test_a_built_in_link_names_only_its_target() -> None:
    link = view_link("All hosts", "searchhost", include_context=True)

    assert link.to_api().show_filters_and_time_range is False


def test_custom_resolves_one_link_per_entry_with_its_filters(
    admin_permissions: UserPermissions,
) -> None:
    links = _links(
        _linked(
            ContextualLinkCustom(
                type="custom",
                links=[_DOWN_HOSTS, dataclasses.replace(_DOWN_HOSTS, description="Other")],
                show_filters_and_time_range=True,
            )
        ),
        admin_permissions,
    )

    assert [(link.description, link.filters) for link in links] == [
        ("Down hosts", [{"filter_id": "hoststate"}]),
        ("Other", [{"filter_id": "hoststate"}]),
    ]


@pytest.mark.usefixtures("load_config", "request_context")
def test_the_saved_arm_resolves_no_link(monkeypatch: pytest.MonkeyPatch) -> None:
    impersonating(monkeypatch, {WIDGET_ID: dashboard_widget()})
    source = SavedWidgetContent(type="saved", widget_id=WIDGET_ID)

    with resolve_widget(
        api_context(dashboard_token()), source, _is_stats, lambda _content, _context: _BUILT_IN
    ) as widget:
        assert widget.links == []


@pytest.mark.usefixtures("load_config", "request_context")
def test_an_inherited_link_to_a_page_the_viewer_cannot_open_resolves_no_link() -> None:
    assert _links(_linked(_INHERITED), UserPermissions({}, {}, {}, [])) == []


def test_a_custom_link_to_a_page_the_viewer_cannot_open_is_left_out(
    admin_permissions: UserPermissions,
) -> None:
    gone = dataclasses.replace(
        _DOWN_HOSTS, description="Gone", location=VisualLocation(type="views", name="no_such_view")
    )

    links = _links(
        _linked(
            ContextualLinkCustom(
                type="custom", links=[gone, _DOWN_HOSTS], show_filters_and_time_range=True
            )
        ),
        admin_permissions,
    )

    assert [link.description for link in links] == ["Down hosts"]


def test_an_inherited_link_takes_the_title_of_its_target(
    admin_permissions: UserPermissions,
) -> None:
    [link] = _links(_linked(_INHERITED), admin_permissions)

    assert link.title == "Host search"


def test_a_custom_link_takes_the_title_of_its_target(admin_permissions: UserPermissions) -> None:
    [link] = _links(
        _linked(
            ContextualLinkCustom(
                type="custom", links=[_DOWN_HOSTS], show_filters_and_time_range=True
            )
        ),
        admin_permissions,
    )

    assert (link.title, link.description) == ("Host search", "Down hosts")
