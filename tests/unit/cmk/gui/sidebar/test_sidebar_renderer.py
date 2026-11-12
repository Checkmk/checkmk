#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

# mypy: disable-error-code="explicit-any"

import dataclasses
import json
from collections.abc import Iterator
from html import unescape
from pathlib import Path
from typing import Any, override

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import omd_site, SiteId
from cmk.gui import hooks, sidebar, sites
from cmk.gui.config import Config
from cmk.gui.exceptions import MKUserError
from cmk.gui.htmllib.html import html
from cmk.gui.http import request, response
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions, permission_registry
from cmk.gui.sidebar import (
    SidebarRenderer,
    SidebarSnapin,
    SnapinVisibility,
    UserSidebarConfig,
    UserSidebarSnapin,
    VueSidebarSnapin,
)
from cmk.gui.sidebar._snapin import RenderedSnapin, SnapinCache
from cmk.gui.theme.current_theme import theme
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.shared_typing.sidebar import SidebarSnapinComponent
from cmk.utils.redis import disable_redis

USER_PERMISSIONS = UserPermissions({}, {}, {}, [])


class NoisySnapin(SidebarSnapin):
    """A snap-in that fails while rendering."""

    @classmethod
    @override
    def type_name(cls) -> str:
        return "noisy"

    @classmethod
    @override
    def title(cls) -> str:
        return "A very long snap-in title that does not fit into the sidebar"

    @classmethod
    @override
    def description(cls) -> str:
        return "Noisy"

    @override
    def styles(self) -> str | None:
        return ".noisy { color: red; }"

    @override
    def show(self, config: Config) -> None:
        raise ValueError("snapin exploded")


class QuietSnapin(SidebarSnapin):
    @classmethod
    @override
    def type_name(cls) -> str:
        return "quiet"

    @classmethod
    @override
    def title(cls) -> str:
        return "Quiet"

    @classmethod
    @override
    def description(cls) -> str:
        return "Quiet"

    @classmethod
    @override
    def has_show_more_items(cls) -> bool:
        return True

    @override
    def show(self, config: Config) -> None:
        html.write_text_permissive("quiet body")


class MarkupSnapin(SidebarSnapin):
    """A snap-in whose description carries markup, like a published custom sidebar element."""

    text = ""

    @classmethod
    @override
    def type_name(cls) -> str:
        return "markup"

    @classmethod
    @override
    def title(cls) -> str:
        return "Markup"

    @classmethod
    @override
    def description(cls) -> str:
        return cls.text

    @override
    def show(self, config: Config) -> None:
        html.write_text_permissive("markup body")


class CachedSnapin(SidebarSnapin):
    @classmethod
    @override
    def type_name(cls) -> str:
        return "cached"

    @classmethod
    @override
    def title(cls) -> str:
        return "Cached"

    @classmethod
    @override
    def description(cls) -> str:
        return "Cached"

    @classmethod
    @override
    def cache_rendered_content(cls) -> bool:
        return True

    @override
    def show(self, config: Config) -> None:
        html.write_text_permissive("fresh body")


class OtherCachedSnapin(CachedSnapin):
    @classmethod
    @override
    def type_name(cls) -> str:
        return "other_cached"

    @override
    def show(self, config: Config) -> None:
        html.write_text_permissive("other body")


class VariantCachedSnapin(CachedSnapin):
    """A cached snap-in whose content depends on user state, like the fold state of Master control"""

    variant = "open"

    @classmethod
    @override
    def type_name(cls) -> str:
        return "variant_cached"

    @override
    def cache_variant(self) -> str:
        return self.variant


COMPONENT = SidebarSnapinComponent(type="greeting", props={"name": "sidebar"})


class ComponentSnapin(VueSidebarSnapin):
    @classmethod
    @override
    def type_name(cls) -> str:
        return "component"

    @classmethod
    @override
    def title(cls) -> str:
        return "Component"

    @classmethod
    @override
    def description(cls) -> str:
        return "Component"

    @override
    def component(self, config: Config) -> SidebarSnapinComponent:
        return COMPONENT

    @override
    def show(self, config: Config) -> None:
        raise AssertionError("a component snap-in must not be rendered as HTML")


class FailingComponentSnapin(ComponentSnapin):
    @classmethod
    @override
    def type_name(cls) -> str:
        return "failing_component"

    @override
    def component(self, config: Config) -> SidebarSnapinComponent:
        raise ValueError("no stage information")


@pytest.fixture(name="permissive_user", autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def fixture_permissive_user(
    request_context: None,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    with monkeypatch.context() as m:
        m.setattr(user, "confdir", Path(""))
        m.setattr(user, "may", lambda x: True)  # noqa: ARG005
        yield


@pytest.fixture(name="extra_snapins")
def fixture_extra_snapins() -> Iterator[None]:
    """Registers the local test snap-ins and removes them again, including permissions."""
    for snapin in (
        NoisySnapin,
        QuietSnapin,
        MarkupSnapin,
        CachedSnapin,
        OtherCachedSnapin,
        VariantCachedSnapin,
        ComponentSnapin,
        FailingComponentSnapin,
    ):
        sidebar.snapin_registry.register(snapin)
    try:
        yield
    finally:
        for snapin in (
            NoisySnapin,
            QuietSnapin,
            MarkupSnapin,
            CachedSnapin,
            OtherCachedSnapin,
            VariantCachedSnapin,
            ComponentSnapin,
            FailingComponentSnapin,
        ):
            sidebar.snapin_registry.unregister(snapin.type_name())
            permission_registry.unregister(snapin.permission_name())


def _page_context(config: Config) -> PageContext:
    return PageContext(
        config=config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(config, all_permissions()),
    )


def _only_test_snapins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Limits the snap-in universe to the local test snap-ins.

    Rendering every registered snap-in would reach for livestatus, which says nothing about
    the code under test here."""
    monkeypatch.setattr(
        "cmk.gui.sidebar.all_snapins",
        lambda: {"quiet": QuietSnapin, "noisy": NoisySnapin},
    )


def _user_snapin(
    snapin: type[SidebarSnapin], visibility: SnapinVisibility = SnapinVisibility.OPEN
) -> UserSidebarSnapin:
    return UserSidebarSnapin(snapin, visibility)


def test_user_sidebar_snapin_inequality() -> None:
    assert _user_snapin(QuietSnapin) != _user_snapin(NoisySnapin)
    assert _user_snapin(QuietSnapin) != "not a snapin"
    assert _user_snapin(QuietSnapin) != _user_snapin(QuietSnapin, SnapinVisibility.CLOSED)
    assert _user_snapin(QuietSnapin) == _user_snapin(QuietSnapin)


def test_legacy_dict_snapins_become_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pre-1.5 plug-ins declared snap-ins as dictionaries; they are wrapped into classes so
    the rest of the sidebar only has to deal with one shape."""
    rendered: list[str] = []
    with monkeypatch.context() as m:
        m.setattr(
            sidebar,
            "sidebar_snapins",
            {
                "legacy": {
                    "title": "Legacy",
                    "description": "An old snap-in",
                    "render": lambda: rendered.append("rendered"),
                    "allowed": ["admin"],
                    "refresh": True,
                    "restart": True,
                    "styles": ".legacy {}",
                }
            },
        )
        sidebar.transform_old_dict_based_snapins()
        try:
            snapin = sidebar.snapin_registry["legacy"]

            assert snapin.type_name() == "legacy"
            assert snapin.title() == "Legacy"
            assert snapin.description() == "An old snap-in"
            assert snapin.allowed_roles() == ["admin"]
            assert snapin.refresh_regularly() is True
            assert snapin.refresh_on_restart() is True
            assert snapin().styles() == ".legacy {}"

            snapin().show(Config())
            assert rendered == ["rendered"]
        finally:
            sidebar.snapin_registry.unregister("legacy")
            permission_registry.unregister("sidesnap.legacy")


def test_legacy_dict_snapins_default_the_optional_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            sidebar,
            "sidebar_snapins",
            {"legacy": {"title": "Legacy", "render": lambda: None, "allowed": ["admin"]}},
        )
        sidebar.transform_old_dict_based_snapins()
        try:
            snapin = sidebar.snapin_registry["legacy"]

            assert snapin.description() == ""
            assert snapin.refresh_regularly() is False
            assert snapin.refresh_on_restart() is False
            assert snapin().styles() is None
        finally:
            sidebar.snapin_registry.unregister("legacy")
            permission_registry.unregister("sidesnap.legacy")


@pytest.mark.usefixtures("extra_snapins")
def test_vue_snapin_config_carries_the_refresh_behaviour(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as m:
        m.setattr(user, "get_show_more_setting", lambda more_id: True)  # noqa: ARG005
        config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
            _user_snapin(QuietSnapin), None, Config()
        )

    assert config.name == "quiet"
    assert config.title == "Quiet"
    assert config.has_show_more_items is True
    assert config.show_more_active is True
    assert config.open is True


@pytest.mark.usefixtures("extra_snapins")
def test_vue_snapin_config_carries_the_initial_data_of_a_component_snapin() -> None:
    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(ComponentSnapin), None, Config()
    )

    assert config.component == COMPONENT


@pytest.mark.usefixtures("extra_snapins")
def test_vue_snapin_config_shows_the_error_of_a_failing_component_snapin() -> None:
    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(FailingComponentSnapin), None, Config()
    )

    assert config.component is None
    assert "no stage information" in str(config.content)


@pytest.mark.usefixtures("extra_snapins")
def test_vue_snapin_config_of_a_legacy_snapin_names_no_component() -> None:
    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(QuietSnapin), None, Config()
    )

    assert config.component is None


@pytest.mark.usefixtures("extra_snapins")
def test_vue_snapin_config_of_a_closed_snapin() -> None:
    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(QuietSnapin, SnapinVisibility.CLOSED), None, Config()
    )

    assert config.open is False


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_vue_snapin_config_embeds_the_cached_content(load_config: Config) -> None:
    _seed_cached_snapin(load_config)

    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(CachedSnapin), SnapinCache.for_logged_in_user(load_config), Config()
    )

    assert config.content == "cached body"


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_vue_snapin_config_without_cached_content_leaves_it_to_the_client(
    load_config: Config,
) -> None:
    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(CachedSnapin), SnapinCache.for_logged_in_user(load_config), Config()
    )

    assert config.content is None


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_vue_snapin_config_never_embeds_content_of_a_snapin_that_is_not_cached(
    load_config: Config,
) -> None:
    SnapinCache.for_logged_in_user(load_config).render(
        "quiet", lambda: RenderedSnapin(content="stored anyway", failed=False), use_cached=False
    )

    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(QuietSnapin), SnapinCache.for_logged_in_user(load_config), Config()
    )

    assert config.content is None


def _seed_variant_cached_snapin(config: Config, variant: str) -> None:
    SnapinCache.for_logged_in_user(config).render(
        "variant_cached",
        lambda: RenderedSnapin(content=f"{variant} body", failed=False),
        use_cached=False,
        variant=variant,
    )


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_vue_snapin_config_embeds_the_content_cached_for_the_current_variant(
    load_config: Config,
) -> None:
    _seed_variant_cached_snapin(load_config, "open")

    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(VariantCachedSnapin), SnapinCache.for_logged_in_user(load_config), Config()
    )

    assert config.content == "open body"


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_vue_snapin_config_never_embeds_content_cached_for_another_variant(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _seed_variant_cached_snapin(load_config, "open")
    monkeypatch.setattr(VariantCachedSnapin, "variant", "folded")

    config = SidebarRenderer()._migrate_to_vue_sidbar_snapin_config(  # noqa: SLF001
        _user_snapin(VariantCachedSnapin), SnapinCache.for_logged_in_user(load_config), Config()
    )

    assert config.content is None


def _sidebar_payload(rendered: str) -> dict[str, Any]:
    start = rendered.index("<cmk-sidebar")
    tag = rendered[start : rendered.index(">", start)]
    payload: dict[str, Any] = json.loads(unescape(tag.split('data="', 1)[1].rsplit('"', 1)[0]))
    return payload


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_snapin_bar_embeds_the_cached_content_of_the_page(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _seed_cached_snapin(load_config)
    monkeypatch.setattr(
        UserSidebarConfig,
        "_user_config",
        lambda self: {"fold": False, "snapins": [("cached", "open"), ("quiet", "open")]},  # noqa: ARG005
    )
    user_config = UserSidebarConfig(
        user, load_config.sidebar, UserPermissions.from_config(load_config, all_permissions())
    )

    with output_funnel.plugged():
        SidebarRenderer()._show_snapin_bar(  # noqa: SLF001
            load_config, user_config, show_scrollbar=False, sidebar_update_interval=30.0
        )
        rendered = output_funnel.drain()

    assert {s["name"]: s["content"] for s in _sidebar_payload(rendered)["snapins"]} == {
        "cached": "cached body",
        "quiet": None,
    }


def test_icon_path_is_none_without_a_custom_logo(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(theme, "has_custom_logo", lambda name: False)  # noqa: ARG005
        assert sidebar._get_icon_path() is None  # noqa: SLF001


def test_icon_path_of_a_custom_logo(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(theme, "has_custom_logo", lambda name: True)  # noqa: ARG005
        m.setattr(theme, "detect_icon_path", lambda icon_name, prefix: "images/navbar_logo.svg")  # noqa: ARG005
        assert sidebar._get_icon_path() == "images/navbar_logo.svg"  # noqa: SLF001


@pytest.mark.usefixtures("extra_snapins")
def test_used_snapins_lists_the_configured_snapins(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("quiet", "open")]},  # noqa: ARG005
        )
        assert sidebar._used_snapins(Config(), USER_PERMISSIONS) == ["quiet"]  # noqa: SLF001


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_ajax_snapin_renders_the_requested_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "quiet")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("quiet", "open")]},  # noqa: ARG005
        )
        sidebar.ajax_snapin(_page_context(load_config))

    assert "quiet body" in json.loads(response.get_data())[0]


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_ajax_snapin_renders_several_snapins_by_name(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("names", "quiet,not_configured")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("quiet", "open")]},  # noqa: ARG005
        )
        sidebar.ajax_snapin(_page_context(load_config))

    assert len(json.loads(response.get_data())) == 1


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_ajax_snapin_leaves_a_component_snapin_to_its_component(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("names", "component,quiet")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {  # noqa: ARG005
                "fold": False,
                "snapins": [("component", "open"), ("quiet", "open")],
            },
        )
        sidebar.ajax_snapin(_page_context(load_config))

    component_content, quiet_content = json.loads(response.get_data())
    assert component_content == ""
    assert "quiet body" in quiet_content


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_ajax_snapin_reports_a_failing_snapin_without_failing_the_request(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "noisy")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("noisy", "open")]},  # noqa: ARG005
        )
        sidebar.ajax_snapin(_page_context(load_config))

    assert "snapinexception" in json.loads(response.get_data())[0]


class FakeLiveWithDeadSites:
    def __init__(self, dead_sites: dict[SiteId, object] | None = None) -> None:
        self._dead_sites = dict(dead_sites or {})

    def dead_sites(self) -> dict[SiteId, object]:
        return self._dead_sites

    def let_site_die(self, site_id: SiteId) -> None:
        self._dead_sites[site_id] = {}


def _request_cached_snapin(
    monkeypatch: pytest.MonkeyPatch,
    config: Config,
    live: FakeLiveWithDeadSites | None = None,
) -> str | None:
    request.set_var("name", "cached")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("cached", "open")]},  # noqa: ARG005
        )
        fake_live = live or FakeLiveWithDeadSites()
        m.setattr(sites, "live", lambda: fake_live)
        sidebar.ajax_snapin(_page_context(config))
    content: str | None = json.loads(response.get_data())[0]
    return content


def _seed_cached_snapin(config: Config) -> None:
    SnapinCache.for_logged_in_user(config).render(
        "cached", lambda: RenderedSnapin(content="cached body", failed=False), use_cached=False
    )


def _cached_snapin_content(config: Config) -> str:
    content = SnapinCache.for_logged_in_user(config).render(
        "cached", lambda: RenderedSnapin(content="rendered again", failed=False), use_cached=True
    )
    assert content is not None
    return content


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_serves_cached_content_by_default(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _seed_cached_snapin(load_config)

    assert _request_cached_snapin(monkeypatch, load_config) == "cached body"


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_leaves_a_snapin_another_request_renders_unchanged(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("cached", "1")
    answers: list[str | None] = []

    def render_while_another_request_asks() -> RenderedSnapin:
        answers.append(_request_cached_snapin(monkeypatch, load_config))
        return RenderedSnapin(content="other request", failed=False)

    SnapinCache.for_logged_in_user(load_config).render(
        "cached", render_while_another_request_asks, use_cached=True
    )

    assert answers == [None]


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_renders_fresh_content_when_the_cache_is_declined(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _seed_cached_snapin(load_config)
    request.set_var("cached", "0")

    assert "fresh body" in str(_request_cached_snapin(monkeypatch, load_config))


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_stores_fresh_content_for_later_requests(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _request_cached_snapin(monkeypatch, load_config)

    assert "fresh body" in _cached_snapin_content(load_config)


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_does_not_store_content_rendered_while_a_site_died(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    live = FakeLiveWithDeadSites()
    monkeypatch.setattr(
        CachedSnapin,
        "show",
        lambda self, config: live.let_site_die(SiteId("heute")),  # noqa: ARG005
    )

    _request_cached_snapin(monkeypatch, load_config, live)

    assert _cached_snapin_content(load_config) == "rendered again"


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_stores_content_despite_a_site_that_was_dead_before(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    _request_cached_snapin(monkeypatch, load_config, FakeLiveWithDeadSites({SiteId("remote"): {}}))

    assert "fresh body" in _cached_snapin_content(load_config)


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_does_not_store_later_snapins_of_a_request_in_which_a_site_died(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    live = FakeLiveWithDeadSites()
    monkeypatch.setattr(
        CachedSnapin,
        "show",
        lambda self, config: live.let_site_die(SiteId("heute")),  # noqa: ARG005
    )
    monkeypatch.setattr(
        sidebar.UserSidebarConfig,
        "_user_config",
        lambda self: {  # noqa: ARG005
            "fold": False,
            "snapins": [("cached", "open"), ("other_cached", "open")],
        },
    )
    monkeypatch.setattr(sites, "live", lambda: live)
    request.set_var("names", "cached,other_cached")
    request.set_var("cached", "0")

    sidebar.ajax_snapin(_page_context(load_config))

    assert (
        SnapinCache.for_logged_in_user(load_config).render(
            "other_cached",
            lambda: RenderedSnapin(content="rendered again", failed=False),
            use_cached=True,
        )
        == "rendered again"
    )


@pytest.mark.parametrize(
    "hook_name",
    [
        pytest.param("commands-executed", id="command"),
        pytest.param("failed-notifications-acknowledged", id="failed-notifications-confirmed"),
    ],
)
@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_hook_drops_the_cached_snapins_of_the_user(hook_name: str, load_config: Config) -> None:
    _seed_cached_snapin(load_config)

    hooks.call(hook_name)

    assert _cached_snapin_content(load_config) == "rendered again"


@pytest.mark.usefixtures("extra_snapins", "snapin_cache_store")
def test_ajax_snapin_does_not_store_an_incomplete_rendering(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    monkeypatch.setattr(
        CachedSnapin,
        "show",
        lambda self, config: self.mark_rendered_incompletely(),  # noqa: ARG005
    )

    _request_cached_snapin(monkeypatch, load_config)

    assert _cached_snapin_content(load_config) == "rendered again"


@pytest.mark.usefixtures("patch_theme")
def test_ajax_snapin_skips_a_restart_snapin_without_a_restart(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    """A snap-in that only refreshes on restart is polled like the others; without a restart
    it answers with an empty body so the client keeps its current content."""
    request.set_var("name", "hostgroups")
    request.set_var("since", "1000")
    with monkeypatch.context() as m:
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("hostgroups", "open")]},  # noqa: ARG005
        )
        m.setattr(sites, "states", dict)
        sidebar.ajax_snapin(_page_context(load_config))

    assert json.loads(response.get_data()) == [""]


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_open_close_rejects_an_invalid_state(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "quiet")
    request.set_var("state", "sideways")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        with pytest.raises(MKUserError, match="Invalid state"):
            sidebar.AjaxOpenCloseSnapin().page(_page_context(load_config))


def test_open_close_needs_the_configure_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(user, "may", lambda x: x != "general.configure_sidebar")
        m_save = _NeverCalled()
        m.setattr(sidebar.UserSidebarConfig, "save", m_save)

        assert sidebar.AjaxOpenCloseSnapin().page(_page_context(load_config)) is None


def test_open_close_without_a_snapin_name(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)

        assert sidebar.AjaxOpenCloseSnapin().page(_page_context(load_config)) is None


@pytest.mark.usefixtures("extra_snapins")
def test_open_close_of_a_snapin_that_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "quiet")
    request.set_var("state", "closed")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )

        assert sidebar.AjaxOpenCloseSnapin().page(_page_context(load_config)) is None


def test_move_snapin_without_a_name(monkeypatch: pytest.MonkeyPatch, load_config: Config) -> None:
    with monkeypatch.context() as m:
        m.setattr(sidebar.UserSidebarConfig, "_load", _NeverCalled())

        sidebar.move_snapin(_page_context(load_config))


def test_add_snapin_needs_the_configure_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(user, "may", lambda x: x != "general.configure_sidebar")
        with pytest.raises(MKGeneralException, match="not allowed"):
            sidebar.AjaxAddSnapin().page(_page_context(load_config))


def test_add_snapin_rejects_an_unknown_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "no_such_snapin")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        with pytest.raises(MKUserError, match="Invalid sidebar element"):
            sidebar.AjaxAddSnapin().page(_page_context(load_config))


@pytest.mark.usefixtures("extra_snapins")
def test_add_snapin_rejects_an_already_enabled_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "quiet")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("quiet", "open")]},  # noqa: ARG005
        )
        with pytest.raises(MKUserError, match="already enabled"):
            sidebar.AjaxAddSnapin().page(_page_context(load_config))


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_add_snapin_returns_the_rendered_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "quiet")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        m.setattr(sidebar.UserSidebarConfig, "save", lambda self: None)  # noqa: ARG005
        result = sidebar.AjaxAddSnapin().page(_page_context(load_config))

    assert isinstance(result, dict)
    assert result["name"] == "quiet"
    assert "quiet body" in str(result["content"])


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_add_snapin_returns_the_component_built_when_it_is_added(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "component")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        m.setattr(sidebar.UserSidebarConfig, "save", lambda self: None)  # noqa: ARG005
        result = sidebar.AjaxAddSnapin().page(_page_context(load_config))

    assert result == {
        "name": "component",
        "url": None,
        "content": "",
        "component": dataclasses.asdict(COMPONENT),
    }


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_add_snapin_shows_the_error_of_a_failing_component_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    request.set_var("name", "failing_component")
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.check_csrf_token", lambda _session, _request, **_kwargs: None)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        m.setattr(sidebar.UserSidebarConfig, "save", lambda self: None)  # noqa: ARG005
        result = sidebar.AjaxAddSnapin().page(_page_context(load_config))

    assert isinstance(result, dict)
    assert result["component"] is None
    assert "no stage information" in str(result["content"])


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_offer_a_component_snapin_without_html_preview(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr("cmk.gui.sidebar.all_snapins", lambda: {"component": ComponentSnapin})
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        available = sidebar.AjaxGetAvialableSnapins().page(_page_context(load_config))

    assert isinstance(available, list)
    (offered,) = available
    assert offered["component"] == dataclasses.asdict(COMPONENT)
    assert offered["content"] is None


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_show_the_error_of_a_failing_component_snapin_only(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar.all_snapins",
            lambda: {"component": ComponentSnapin, "failing_component": FailingComponentSnapin},
        )
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        available = sidebar.AjaxGetAvialableSnapins().page(_page_context(load_config))

    assert isinstance(available, list)
    offered, failing = available
    assert offered["component"] == dataclasses.asdict(COMPONENT)
    assert failing["component"] is None
    assert "no stage information" in failing["content"]


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_exclude_the_configured_ones(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m:
        _only_test_snapins(m)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": [("quiet", "open")]},  # noqa: ARG005
        )
        available = sidebar.AjaxGetAvialableSnapins().page(_page_context(load_config))

    assert isinstance(available, list)
    names = [entry["name"] for entry in available]
    assert "quiet" not in names
    assert "noisy" in names


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_preview_a_failing_snapin(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    """The add dialog renders every element as a preview; one that raises must show its
    error in place instead of emptying the whole dialog."""
    with monkeypatch.context() as m:
        _only_test_snapins(m)
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        available = sidebar.AjaxGetAvialableSnapins().page(_page_context(load_config))

    assert isinstance(available, list)
    noisy = next(entry for entry in available if entry["name"] == "noisy")
    assert "snapinexception" in str(noisy["content"])


def _available_description(
    monkeypatch: pytest.MonkeyPatch, config: Config, description: str
) -> str:
    with monkeypatch.context() as m:
        m.setattr(MarkupSnapin, "text", description)
        m.setattr("cmk.gui.sidebar.all_snapins", lambda: {"markup": MarkupSnapin})
        m.setattr(
            sidebar.UserSidebarConfig,
            "_user_config",
            lambda self: {"fold": False, "snapins": []},  # noqa: ARG005
        )
        available = sidebar.AjaxGetAvialableSnapins().page(_page_context(config))

    assert isinstance(available, list)
    rendered: str = available[0]["description"]
    return rendered


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_escape_script_in_a_description(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    description = _available_description(monkeypatch, load_config, '<img src=x onerror="alert(1)">')

    assert description == "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"


@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_keep_simple_formatting_in_a_description(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    description = _available_description(monkeypatch, load_config, "Use <b>this</b><br>")

    assert description == "Use <b>this</b><br>"


@pytest.mark.parametrize(
    "link",
    [
        pytest.param('<a href="https://example.com">site</a>', id="https"),
        pytest.param('<a href="javascript:alert(1)">site</a>', id="javascript"),
    ],
)
@pytest.mark.usefixtures("patch_theme", "extra_snapins")
def test_available_snapins_show_a_link_in_a_description_as_text(
    monkeypatch: pytest.MonkeyPatch, load_config: Config, link: str
) -> None:
    description = _available_description(monkeypatch, load_config, link)

    assert "<a" not in description
    assert "&lt;a href=" in description


@pytest.mark.usefixtures("extra_snapins")
def test_set_snapin_site_rejects_an_unknown_snapin(load_config: Config) -> None:
    request.set_var("ident", "no_such_snapin")

    with pytest.raises(MKUserError, match="Invalid ident"):
        sidebar.ajax_set_snapin_site(_page_context(load_config))


@pytest.mark.usefixtures("extra_snapins")
def test_set_snapin_site_rejects_an_unknown_site(load_config: Config) -> None:
    """The site is written into the user's profile and later used as a livestatus filter, so
    it has to be one of the configured sites."""
    request.set_var("ident", "quiet")
    request.set_var("site", "no_such_site")

    with pytest.raises(MKUserError, match="Invalid site"):
        sidebar.ajax_set_snapin_site(_page_context(load_config))


@pytest.mark.usefixtures("extra_snapins")
def test_set_snapin_site_stores_all_sites(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    saved: dict[str, Any] = {}
    request.set_var("ident", "quiet")
    request.set_var("site", "")
    with monkeypatch.context() as m:
        m.setattr(user, "load_file", lambda *args, **kwargs: {})  # noqa: ARG005
        m.setattr(user, "save_file", lambda name, content: saved.update({name: content}))
        sidebar.ajax_set_snapin_site(_page_context(load_config))

    assert saved == {"sidebar_sites": {"quiet": ""}}


@pytest.mark.usefixtures("extra_snapins")
def test_set_snapin_site_stores_a_configured_site(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    saved: dict[str, Any] = {}
    request.set_var("ident", "quiet")
    request.set_var("site", "NO_SITE")
    with monkeypatch.context() as m:
        m.setattr(
            "cmk.gui.sidebar.get_configured_site_choices",
            lambda: [(SiteId("NO_SITE"), "Local site")],
        )
        m.setattr(user, "load_file", lambda *args, **kwargs: {})  # noqa: ARG005
        m.setattr(user, "save_file", lambda name, content: saved.update({name: content}))
        sidebar.ajax_set_snapin_site(_page_context(load_config))

    assert saved == {"sidebar_sites": {"quiet": "NO_SITE"}}


class _NeverCalled:
    def __call__(self, *args: object, **kwargs: object) -> None:  # noqa: ARG002
        raise AssertionError("must not be called")


def test_renderer_writes_the_content_between_navigation_and_close(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    """Chrome-bearing pages render their body into the same document as the sidebar, so the
    content has to land inside the opened content area."""
    calls: list[str] = []
    with monkeypatch.context() as m:
        m.setattr(
            SidebarRenderer,
            "render_main_navigation_with_open_content_area",
            lambda self, nav: calls.append("open"),  # noqa: ARG005
        )
        m.setattr(
            SidebarRenderer,
            "render_main_navigation_close",
            lambda self: calls.append("close"),  # noqa: ARG005
        )
        with output_funnel.plugged():
            SidebarRenderer().show(
                config=load_config,
                user_permissions=USER_PERMISSIONS,
                content=html.render_div("body"),
                sidebar_config=load_config.sidebar,
                screenshot_mode=False,
                sidebar_notify_interval=None,
                start_url="index.py",
                show_scrollbar=False,
                sidebar_update_interval=30.0,
                kiosk=False,
            )
            rendered = output_funnel.drain()

    assert calls == ["open", "close"]
    assert "<div>body</div>" in rendered


def test_renderer_without_content(monkeypatch: pytest.MonkeyPatch, load_config: Config) -> None:
    with monkeypatch.context() as m:
        m.setattr(
            SidebarRenderer,
            "render_main_navigation_with_open_content_area",
            lambda self, nav: None,  # noqa: ARG005
        )
        m.setattr(SidebarRenderer, "render_main_navigation_close", lambda self: None)  # noqa: ARG005
        with output_funnel.plugged():
            SidebarRenderer().show(
                config=load_config,
                user_permissions=USER_PERMISSIONS,
                content=None,
                sidebar_config=load_config.sidebar,
                screenshot_mode=False,
                sidebar_notify_interval=None,
                start_url="index.py",
                show_scrollbar=False,
                sidebar_update_interval=30.0,
                kiosk=False,
            )
            assert output_funnel.drain() == ""


@pytest.mark.usefixtures("patch_theme", "load_config")
def test_body_start_marks_screenshot_mode() -> None:
    with output_funnel.plugged():
        SidebarRenderer()._show_body_start(  # noqa: SLF001
            screenshot_mode=True, sidebar_notify_interval=None, kiosk=False
        )
        rendered = output_funnel.drain()

    assert "screenshotmode" in rendered
    assert "side" in rendered


@pytest.mark.usefixtures("patch_theme", "load_config")
def test_body_start_of_a_kiosk_page_has_no_sidebar_shell() -> None:
    """Kiosk pages (widget iframes) host no sidebar, so they must not get its body styling."""
    with output_funnel.plugged():
        SidebarRenderer()._show_body_start(  # noqa: SLF001
            screenshot_mode=False, sidebar_notify_interval=None, kiosk=True
        )
        rendered = output_funnel.drain()

    assert 'class="side"' not in rendered


@pytest.mark.usefixtures("patch_theme")
def test_sidebar_is_replaced_by_a_placeholder_without_the_permission(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    """The navigation container is always present so the layout does not shift; it just
    stays empty for users who may not see the sidebar."""
    with monkeypatch.context() as m:
        m.setattr(user, "may", lambda x: x != "general.see_sidebar")
        with output_funnel.plugged():
            SidebarRenderer()._show_sidebar(  # noqa: SLF001
                load_config,
                USER_PERMISSIONS,
                load_config.sidebar,
                "index.py",
                show_scrollbar=False,
                sidebar_update_interval=30.0,
            )
            rendered = output_funnel.drain()

    assert rendered == '<div id="check_mk_navigation"></div>'


def test_page_side_uses_the_configured_sidebar(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    seen: dict[str, Any] = {}

    def _show(self: SidebarRenderer, **kwargs: Any) -> None:
        seen.update(kwargs)

    with monkeypatch.context() as m:
        m.setattr(SidebarRenderer, "show", _show)
        sidebar.page_side(_page_context(dataclasses.replace(load_config, screenshotmode=True)))

    assert seen["kiosk"] is False
    assert seen["content"] is None
    assert seen["screenshot_mode"] is True


@pytest.mark.usefixtures("patch_theme")
def test_page_with_navigation_is_titled_after_the_configured_page_heading(
    load_config: Config,
) -> None:
    """The browser tab shows the global setting "Page title", not the page's own title."""
    config = dataclasses.replace(load_config, page_heading="Monitoring %s")
    site_alias = config.sites[omd_site()]["alias"]

    with output_funnel.plugged():
        SidebarRenderer().show(
            config=config,
            user_permissions=USER_PERMISSIONS,
            content=None,
            sidebar_config=[],
            screenshot_mode=False,
            sidebar_notify_interval=None,
            start_url="dashboard.py",
            show_scrollbar=False,
            sidebar_update_interval=30.0,
            kiosk=True,
        )
        rendered = output_funnel.drain()

    assert f"<title>Monitoring {site_alias}</title>" in rendered


def test_pages_embed_no_snapin_content_while_redis_is_disabled(load_config: Config) -> None:
    with disable_redis():
        assert SnapinCache.for_page_of_logged_in_user(load_config) is None


@pytest.mark.usefixtures("patch_theme", "with_user_login")
def test_page_without_sidebar_permission_still_offers_the_session_dialog(
    monkeypatch: pytest.MonkeyPatch, load_config: Config
) -> None:
    with monkeypatch.context() as m, output_funnel.plugged():
        m.setattr(user, "may", lambda permission: permission != "general.see_sidebar")
        SidebarRenderer().show(
            config=load_config,
            user_permissions=USER_PERMISSIONS,
            content=None,
            sidebar_config=[],
            screenshot_mode=False,
            sidebar_notify_interval=None,
            start_url="dashboard.py",
            show_scrollbar=False,
            sidebar_update_interval=30.0,
            kiosk=False,
        )
        rendered = output_funnel.drain()

    assert "<cmk-sidebar" not in rendered
    assert "<cmk-session-expired" in rendered
