#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

"""Status sidebar rendering"""

import contextlib
import copy
import functools
import json
import traceback
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, override, Protocol, runtime_checkable

import cmk.gui.plugins.sidebar as legacy_plugin_api  # astrein: disable=module-layers
import cmk.gui.plugins.sidebar.utils as legacy_plugin_utils  # astrein: disable=module-layers
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import omd_site, SiteId
from cmk.gui import hooks, pagetypes, sites
from cmk.gui.config import Config, get_page_heading
from cmk.gui.dashboard import DashletRegistry
from cmk.gui.dashboard.type_defs import SnapinDashletConfig as SnapinDashletConfig
from cmk.gui.exceptions import MKUserError
from cmk.gui.htmllib.html import html
from cmk.gui.http import request, response
from cmk.gui.i18n import _
from cmk.gui.legacy_plugins import load_web_plugins
from cmk.gui.log import logger
from cmk.gui.logged_in import LoggedInUser, user
from cmk.gui.main_menu import MainMenuRegistry
from cmk.gui.main_navigation import MainNavigation
from cmk.gui.openapi.framework.registry import VersionedEndpointRegistry
from cmk.gui.openapi.restful_objects.endpoint_family import EndpointFamilyRegistry
from cmk.gui.pages import (
    AjaxPage,
    page_registry,
    PageContext,
    PageEndpoint,
    PageRegistry,
    PageResult,
)
from cmk.gui.permissions import PermissionSectionRegistry
from cmk.gui.product_usage_analytics.popup import render_product_usage_analytics_popup
from cmk.gui.theme.current_theme import theme
from cmk.gui.user_sites import get_configured_site_choices
from cmk.gui.userdb import get_saml_connections_for_current_site, load_custom_attr
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.shared_typing.main_menu import NavItemTopic
from cmk.shared_typing.session_expired import SamlConnection, SessionExpired
from cmk.shared_typing.sidebar import SidebarConfig, SidebarSnapinComponent
from cmk.shared_typing.sidebar import SidebarSnapin as SidebarSnapinConfig
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.escaping import escape_text
from cmk.web.utils.html import HTML

from . import _snapin
from ._openapi.registration import register as register_openapi_endpoints
from ._snapin import all_snapins as all_snapins
from ._snapin import begin_footnote_links as begin_footnote_links
from ._snapin import bulletlink as bulletlink
from ._snapin import CustomizableSidebarSnapin as CustomizableSidebarSnapin
from ._snapin import CustomSnapins as CustomSnapins
from ._snapin import default_view_menu_topics as default_view_menu_topics
from ._snapin import end_footnote_links as end_footnote_links
from ._snapin import footnotelinks as footnotelinks
from ._snapin import heading as heading
from ._snapin import iconlink as iconlink
from ._snapin import link as link
from ._snapin import make_main_menu as make_main_menu
from ._snapin import merge_registered_monitor_topics as merge_registered_monitor_topics
from ._snapin import monitor_menu_topic_registry as monitor_menu_topic_registry
from ._snapin import MonitorMenuTopicContributor as MonitorMenuTopicContributor
from ._snapin import MonitorMenuTopicRegistry as MonitorMenuTopicRegistry
from ._snapin import PageHandlers as PageHandlers
from ._snapin import PERMISSION_SECTION_SIDEBAR_SNAPINS, RenderedSnapin, SnapinCache
from ._snapin import registered_monitor_menu_topics as registered_monitor_menu_topics
from ._snapin import render_link as render_link
from ._snapin import show_main_menu as show_main_menu
from ._snapin import SidebarSnapin as SidebarSnapin
from ._snapin import snapin_registry as snapin_registry
from ._snapin import snapin_site_choice as snapin_site_choice
from ._snapin import snapin_site_choice_variant as snapin_site_choice_variant
from ._snapin import snapin_width as snapin_width
from ._snapin import SnapinRegistry as SnapinRegistry
from ._snapin import view_menu_items as view_menu_items
from ._snapin import VisualItem as VisualItem
from ._snapin import VisualMenuItem as VisualMenuItem
from ._snapin import VueSidebarSnapin as VueSidebarSnapin
from ._snapin import write_snapin_exception as write_snapin_exception
from ._snapin._bookmarks import BookmarkList
from ._snapin_dashlet import SnapinDashlet, SnapinWidgetIFramePage
from .main_menu import (
    MainMenuConfigCreator,
    PageAjaxSidebarChangesMenu,
    PageAjaxSidebarGetMessages,
    PageAjaxSitesAndChanges,
)

# TODO: Kept for pre 1.6 plug-in compatibility
sidebar_snapins: dict[str, dict] = {}


def register(
    page_registry: PageRegistry,
    permission_section_registry: PermissionSectionRegistry,
    snapin_registry_: SnapinRegistry,
    dashlet_registry: DashletRegistry,
    main_menu_registry_: MainMenuRegistry,
    view_menu_topics: Callable[[UserPermissions], list[NavItemTopic]],
    versioned_endpoint_registry: VersionedEndpointRegistry,
    endpoint_family_registry: EndpointFamilyRegistry,
) -> None:
    page_registry.register(PageEndpoint("sidebar_fold", AjaxFoldSnapin()))
    page_registry.register(PageEndpoint("sidebar_openclose", AjaxOpenCloseSnapin()))
    page_registry.register(PageEndpoint("sidebar_ajax_add_snapin", AjaxAddSnapin()))
    page_registry.register(
        PageEndpoint("sidebar_ajax_get_available_snapins", AjaxGetAvialableSnapins())
    )
    page_registry.register(PageEndpoint("side", page_side))
    page_registry.register(PageEndpoint("sidebar_snapin", ajax_snapin))
    page_registry.register(PageEndpoint("sidebar_move_snapin", move_snapin))
    page_registry.register(PageEndpoint("sidebar_ajax_set_snapin_site", ajax_set_snapin_site))
    page_registry.register(PageEndpoint("ajax_sidebar_get_messages", PageAjaxSidebarGetMessages()))
    page_registry.register(
        PageEndpoint("ajax_sidebar_get_number_of_pending_changes", PageAjaxSidebarChangesMenu())
    )
    page_registry.register(
        PageEndpoint("ajax_sidebar_get_sites_and_changes", PageAjaxSitesAndChanges())
    )
    page_registry.register(PageEndpoint("widget_iframe_sidebar", SnapinWidgetIFramePage()))
    permission_section_registry.register(PERMISSION_SECTION_SIDEBAR_SNAPINS)
    _snapin.register(
        snapin_registry_,
        page_registry,
        main_menu_registry_,
        view_menu_topics,
    )
    dashlet_registry.register(SnapinDashlet)
    pagetypes.declare(CustomSnapins)
    pagetypes.declare(BookmarkList)

    register_openapi_endpoints(
        versioned_endpoint_registry=versioned_endpoint_registry,
        endpoint_family_registry=endpoint_family_registry,
    )

    _register_pre_21_plugin_api()
    load_web_plugins("sidebar", globals())
    transform_old_dict_based_snapins()


def _register_pre_21_plugin_api() -> None:
    """Register pre 2.1 "plug-in API"

    This was never an official API, but the names were used by built-in and also 3rd party plugins.

    Our built-in plug-in have been changed to directly import from the .utils module. We add these old
    names to remain compatible with 3rd party plug-ins for now.

    At the moment we define an official plug-in API, we can drop this and require all plug-ins to
    switch to the new API. Until then let's not bother the users with it.

    CMK-12228
    """
    for name, value in [
        ("SidebarSnapin", SidebarSnapin),
        ("CustomizableSidebarSnapin", CustomizableSidebarSnapin),
        ("PageHandlers", PageHandlers),
        ("snapin_registry", snapin_registry),
        ("begin_footnote_links", begin_footnote_links),
        ("bulletlink", bulletlink),
        ("end_footnote_links", end_footnote_links),
        ("footnotelinks", footnotelinks),
        ("heading", heading),
        ("iconlink", iconlink),
        ("link", link),
        ("make_main_menu", make_main_menu),
        ("render_link", render_link),
        ("show_main_menu", show_main_menu),
        ("snapin_site_choice", snapin_site_choice),
        ("snapin_width", snapin_width),
        ("write_snapin_exception", write_snapin_exception),
    ]:
        legacy_plugin_api.__dict__[name] = legacy_plugin_utils.__dict__[name] = value


# Pre Checkmk 1.5 the snapins were declared with dictionaries like this:
#
# sidebar_snapins["about"] = {
#     "title" : _("About Checkmk"),
#     "description" : _("Version information and Links to Documentation, "
#                       "Homepage and Download of Checkmk"),
#     "render" : render_about,
#     "allowed" : [ "admin", "user", "guest" ],
# }
#
# Convert it to objects to be compatible
# TODO: Deprecate this one day.
def transform_old_dict_based_snapins() -> None:
    for snapin_id, snapin in sidebar_snapins.items():

        class LegacySnapin(SidebarSnapin):
            _type_name = snapin_id
            _spec = snapin

            @classmethod
            @override
            def type_name(cls) -> str:
                return cls._type_name

            @classmethod
            @override
            def title(cls) -> str:
                return cls._spec["title"]

            @classmethod
            @override
            def description(cls) -> str:
                return cls._spec.get("description", "")

            @override
            def show(self, config: Config) -> None:
                return self._spec["render"]()

            @classmethod
            @override
            def refresh_regularly(cls) -> bool:
                return cls._spec.get("refresh", False)

            @classmethod
            @override
            def refresh_on_restart(cls) -> bool:
                return cls._spec.get("restart", False)

            @classmethod
            @override
            def allowed_roles(cls) -> list[str]:
                return cls._spec["allowed"]

            @override
            def styles(self) -> str | None:
                return self._spec.get("styles")

        snapin_registry.register(LegacySnapin)


class UserSidebarConfig:
    """Manages the configuration of the users sidebar"""

    def __init__(
        self,
        usr: LoggedInUser,
        default_config: Sequence[tuple[str, str]],
        user_permissions: UserPermissions,
    ) -> None:
        super().__init__()
        self._user = usr
        self._default_config = copy.deepcopy(default_config)
        self._config = self._load(user_permissions)

    @property
    def folded(self) -> bool:
        return self._config["fold"]

    @folded.setter
    def folded(self, value: bool) -> None:
        self._config["fold"] = value

    def add_snapin(self, snapin: UserSidebarSnapin) -> None:
        self.snapins.append(snapin)

    def move_snapin_before(
        self, snapin: UserSidebarSnapin, other: UserSidebarSnapin | None
    ) -> None:
        """Move the given snapin before the other given snapin.
        The other may be None. In this case the snapin is moved to the end.
        """
        self.snapins.remove(snapin)

        if other in self.snapins:
            other_index = self.snapins.index(other)
            self.snapins.insert(other_index, snapin)
        else:
            self.snapins.append(snapin)

    def remove_snapin(self, snapin: UserSidebarSnapin) -> None:
        """Remove the given snapin from the users sidebar"""
        self.snapins.remove(snapin)

    def get_snapin(self, snapin_id: str) -> UserSidebarSnapin:
        for snapin in self.snapins:
            if snapin.snapin_type.type_name() == snapin_id:
                return snapin
        raise KeyError("Snapin %r does not exist" % snapin_id)

    @property
    def snapins(self) -> list[UserSidebarSnapin]:
        return self._config["snapins"]

    def _initial_config(self) -> dict[str, bool | list[dict[str, Any]]]:
        # Filter default config based on each snapin's included_in_default_sidebar() method
        # This allows snapins to control whether they appear in the default configuration
        # based on user attributes or other conditions
        # Custom snap-ins are not part of the static snapin_registry (they are loaded
        # lazily via all_snapins()), so a direct lookup would raise a KeyError here. Keep
        # snap-ins that are not in the registry and let the all_snapins() filter in _load()
        # validate them, instead of crashing the whole sidebar.
        return {
            "snapins": [
                snapin
                for snapin in self._transform_legacy_tuples(self._default_config)
                if snapin["snapin_type_id"] not in snapin_registry
                or snapin_registry[snapin["snapin_type_id"]].included_in_default_sidebar()
            ],
            "fold": False,
        }

    def _user_config(self) -> dict[str, Any]:
        return self._user.get_sidebar_configuration(self._initial_config())

    def _load(self, user_permissions: UserPermissions) -> dict[str, Any]:
        """Load current state of user's sidebar

        Convert from old format (just a snapin list) to the new format
        (dictionary) on the fly"""
        user_config = self._user_config()

        user_config = self._transform_legacy_list_config(user_config)
        user_config["snapins"] = self._transform_legacy_tuples(user_config["snapins"])
        user_config["snapins"] = self._transform_legacy_off_state(user_config["snapins"])

        # Remove not existing (e.g. legacy) snapins
        user_config["snapins"] = [
            e for e in user_config["snapins"] if e["snapin_type_id"] in all_snapins()
        ]

        user_config = self._from_config(user_config)

        # Remove entries the user is not allowed for
        user_config["snapins"] = [
            e for e in user_config["snapins"] if e.snapin_type.may_see(user_permissions)
        ]

        return user_config

    def _transform_legacy_list_config(self, user_config: Any) -> dict[str, Any]:
        if not isinstance(user_config, list):
            return user_config

        return {
            "snapins": user_config,
            "fold": False,
        }

    def _transform_legacy_off_state(self, snapins: list[dict[str, str]]) -> list[dict[str, str]]:
        return [e for e in snapins if e["visibility"] != "off"]

    def _transform_legacy_tuples(self, snapins: Any) -> list[dict[str, Any]]:
        return [entry for entry in (self._snapin_entry(e) for e in snapins) if entry is not None]

    def _snapin_entry(self, snapin: Any) -> dict[str, Any] | None:
        """Normalize one persisted snap-in entry, dropping shapes we cannot interpret.

        A hand-written or otherwise malformed ``sidebar`` entry must not take the whole
        sidebar down, so anything that is neither a legacy ``(id, visibility)`` pair nor a
        complete new-format dictionary is skipped.
        """
        if isinstance(snapin, tuple | list):
            return (
                {"snapin_type_id": snapin[0], "visibility": snapin[1]} if len(snapin) == 2 else None
            )
        if isinstance(snapin, dict) and {"snapin_type_id", "visibility"} <= snapin.keys():
            return snapin
        return None

    def save(self) -> None:
        if self._user.may("general.configure_sidebar"):
            self._user.set_sidebar_configuration(self._to_config())

    def _from_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return {
            "fold": cfg["fold"],
            "snapins": [UserSidebarSnapin.from_config(e) for e in cfg["snapins"]],
        }

    def _to_config(self) -> dict[str, Any]:
        return {
            "fold": self._config["fold"],
            "snapins": [e.to_config() for e in self._config["snapins"]],
        }


class SnapinVisibility(Enum):
    OPEN = "open"
    CLOSED = "closed"


class UserSidebarSnapin:
    """An instance of a snapin that is configured in the users sidebar"""

    @staticmethod
    def from_config(cfg: dict[str, Any]) -> UserSidebarSnapin:
        """Construct a UserSidebarSnapin object from the persisted data structure"""
        snapin_class = all_snapins()[cfg["snapin_type_id"]]
        return UserSidebarSnapin(snapin_class, SnapinVisibility(cfg["visibility"]))

    @staticmethod
    def from_snapin_type_id(snapin_type_id: str) -> UserSidebarSnapin:
        return UserSidebarSnapin(all_snapins()[snapin_type_id])

    def __init__(
        self,
        snapin_type: type[SidebarSnapin],
        visibility: SnapinVisibility = SnapinVisibility.OPEN,
    ) -> None:
        super().__init__()
        self.snapin_type = snapin_type
        self.visible = visibility

    def to_config(self) -> dict[str, Any]:
        return {
            "snapin_type_id": self.snapin_type.type_name(),
            "visibility": self.visible.value,
        }

    @override
    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, UserSidebarSnapin):
            return False

        return self.snapin_type == other.snapin_type and self.visible == other.visible

    @override
    def __ne__(self, other: Any) -> bool:
        return not self.__eq__(other)


class SidebarRenderer:
    def show(
        self,
        *,
        config: Config,
        user_permissions: UserPermissions,
        content: HTML | None,
        sidebar_config: Sequence[tuple[str, str]],
        screenshot_mode: bool,
        sidebar_notify_interval: int | None,
        start_url: str,
        show_scrollbar: bool,
        sidebar_update_interval: float,
        kiosk: bool,
    ) -> None:
        self.render_main_navigation_with_open_content_area(
            nav=MainNavigation(
                config=config,
                user_permissions=user_permissions,
                sidebar_config=sidebar_config,
                start_url=start_url,
                screenshot_mode=screenshot_mode,
                sidebar_notify_interval=sidebar_notify_interval,
                show_scrollbar=show_scrollbar,
                sidebar_update_interval=sidebar_update_interval,
                kiosk=kiosk,
            ),
        )
        if content is not None:
            html.write_html(content)
        self.render_main_navigation_close()

    def render_main_navigation_with_open_content_area(
        self,
        *,
        nav: MainNavigation,
    ) -> None:
        """Render html_head, body open, and the main navigation + sidebar.

        Opens an empty ``#content_area`` div for the page body to render
        into. The caller renders content and then calls
        :meth:`render_main_navigation_close`, which closes ``#content_area``
        and the document.

        The document title is always the configured page heading (global
        setting "Page title"), not the title of the individual page.
        """
        html.html_head(
            get_page_heading(nav.config, omd_site()),
            lang=user.language,
            inject_js_profiling_code=nav.config.inject_js_profiling_code,
            load_frontend_vue=nav.config.load_frontend_vue,
            custom_style_sheet=nav.config.custom_style_sheet,
        )

        self._show_body_start(
            screenshot_mode=nav.screenshot_mode,
            sidebar_notify_interval=nav.sidebar_notify_interval,
            kiosk=nav.kiosk,
        )
        if not nav.kiosk:
            self._show_sidebar(
                nav.config,
                nav.user_permissions,
                nav.sidebar_config,
                nav.start_url,
                show_scrollbar=nav.show_scrollbar,
                sidebar_update_interval=nav.sidebar_update_interval,
            )
        html.open_div(id_="content_area")
        html._main_navigation_open = True  # noqa: SLF001
        if not nav.kiosk:
            hooks.call("content-area-started")

    def render_main_navigation_close(self) -> None:
        """Close the page started by :meth:`render_main_navigation_open`.

        ``#content_area`` is closed by :meth:`HTMLGenerator.body_end` based
        on the ``_main_navigation_open`` flag, so pages that just call
        :func:`html.footer` still produce balanced markup without knowing
        the navigation is there.
        """
        html.body_end()

    def _show_body_start(
        self,
        *,
        screenshot_mode: bool,
        sidebar_notify_interval: int | None,  # noqa: ARG002
        kiosk: bool,
    ) -> None:
        # Chrome-bearing pages now host the main content in the same document as
        # the sidebar, so the body needs both the sidebar's ``body.side`` shell
        # styling and the ``body.main`` styling for the content area (link
        # colors, warnings, the page-menu shortcut/suggestion de-duplication that
        # used to live in the main iframe, ...). Kiosk pages (widget iframes,
        # snapin previews embedded elsewhere) keep only the default ``body.main``.
        # Both paths preserve extra body classes that the page registered via
        # ``html.add_body_css_class`` (e.g. ``view``, ``dashlet``, ``inline``).
        body_classes = list(html._body_classes) if kiosk else ["side", *html._body_classes]  # noqa: SLF001
        if screenshot_mode:
            body_classes.append("screenshotmode")

        if kiosk or not user.may("general.see_sidebar"):
            html.open_body(class_=body_classes, data_theme=theme.get())
            return

        html.open_body(
            class_=body_classes,
            data_theme=theme.get(),
        )

    def _show_sidebar(
        self,
        config: Config,
        user_permissions: UserPermissions,
        sidebar_config: Sequence[tuple[str, str]],
        start_url: str,
        *,
        show_scrollbar: bool,
        sidebar_update_interval: float,
    ) -> None:
        if not user.may("general.see_sidebar"):
            html.div("", id_="check_mk_navigation")
            self._show_session_expired()
            return

        user_config = UserSidebarConfig(user, sidebar_config, user_permissions)

        html.open_div(
            id_="check_mk_navigation",
            class_="min" if user.get_attribute("nav_hide_icons_title") else None,
        )
        self._show_main_menu(start_url, user_permissions)
        self._show_session_expired()
        render_product_usage_analytics_popup(
            active_config=config, user=user, request=request, response=response
        )
        html.close_div()

        # InternalToken users (site secret) have no user id and thus no
        # persisted sidebar position; fall back to the default.
        sidebar_position = (
            load_custom_attr(
                user_id=user.id,
                key="ui_sidebar_position",
                parser=lambda x: None if x == "None" else "left",
            )
            if user.id is not None
            else None
        )
        sidebar_classes = [] if sidebar_position is None else [sidebar_position]
        if user_config.folded:
            sidebar_classes.append("folded")
        html.open_div(
            id_="check_mk_sidebar",
            class_=sidebar_classes,
        )

        self._show_snapin_bar(
            config,
            user_config,
            show_scrollbar=show_scrollbar,
            sidebar_update_interval=sidebar_update_interval,
        )

        html.close_div()

    def _migrate_to_vue_sidbar_snapin_config(
        self, snapin: UserSidebarSnapin, cache: SnapinCache | None, config: Config
    ) -> SidebarSnapinConfig:
        name = snapin.snapin_type.type_name()
        more_id = "sidebar_snapin_%s" % name

        show_more_active = user.get_show_more_setting(more_id)
        snapin_instance = snapin.snapin_type()
        component = (
            _build_snapin_component(snapin_instance, config)
            if isinstance(snapin_instance, VueSidebarSnapin)
            else None
        )

        return SidebarSnapinConfig(
            name=name,
            title=snapin.snapin_type.title(),
            refresh_regularly=snapin.snapin_type.refresh_regularly(),
            refresh_on_restart=snapin.snapin_type.refresh_on_restart(),
            has_show_more_items=snapin.snapin_type.has_show_more_items(),
            show_more_active=show_more_active,
            open=snapin.visible == SnapinVisibility.OPEN,
            content=(
                component.content
                if isinstance(component, _SnapinComponentError)
                else self._cached_content(snapin, cache)
            ),
            component=component if isinstance(component, SidebarSnapinComponent) else None,
        )

    def _cached_content(self, snapin: UserSidebarSnapin, cache: SnapinCache | None) -> str | None:
        if cache is None or not snapin.snapin_type.cache_rendered_content():
            return None
        snapin_instance = snapin.snapin_type()
        return cache.cached(snapin_instance.type_name(), snapin_instance.cache_variant())

    def _show_snapin_bar(
        self,
        config: Config,
        user_config: UserSidebarConfig,
        *,
        show_scrollbar: bool,  # noqa: ARG002
        sidebar_update_interval: float,
    ) -> None:
        cache = (
            SnapinCache.for_page_of_logged_in_user(config)
            if any(s.snapin_type.cache_rendered_content() for s in user_config.snapins)
            else None
        )
        html.vue_component(
            component_name="cmk-sidebar",
            data=asdict(
                SidebarConfig(
                    update_interval=sidebar_update_interval,
                    snapins=[
                        self._migrate_to_vue_sidbar_snapin_config(s, cache, config)
                        for s in user_config.snapins
                    ],
                )
            ),
        )

    def _show_main_menu(self, start_url: str, user_permissions: UserPermissions) -> None:
        html.vue_component(
            "cmk-main-menu",
            data=asdict(
                MainMenuConfigCreator(user_permissions=user_permissions, request=request).create(
                    start_url=user.start_url or start_url, home_icon_path=_get_icon_path()
                )
            ),
        )

    def _show_session_expired(self) -> None:
        if user.id is None:
            return
        html.vue_component(
            "cmk-session-expired",
            data=asdict(
                SessionExpired(
                    username=str(user.id),
                    saml_connections=[
                        SamlConnection(id=connection["id"], name=connection["name"])
                        for connection in get_saml_connections_for_current_site().values()
                    ],
                    password_login=self._login_page_offers_password_login(),
                )
            ),
        )

    @staticmethod
    def _login_page_offers_password_login() -> bool:
        endpoint = page_registry.get("login")
        if endpoint is None or not isinstance(endpoint.handler, _PasswordLoginOffer):
            return True
        return endpoint.handler.offers_password_login()


@runtime_checkable
class _PasswordLoginOffer(Protocol):
    def offers_password_login(self) -> bool: ...


def _get_icon_path() -> str | None:
    if theme.has_custom_logo("navbar_logo"):
        return theme.detect_icon_path(icon_name="navbar_logo", prefix="")
    return None


def page_side(ctx: PageContext) -> None:
    SidebarRenderer().show(
        config=ctx.config,
        user_permissions=ctx.user_permissions,
        content=None,
        sidebar_config=ctx.config.sidebar,
        screenshot_mode=ctx.config.screenshotmode,
        sidebar_notify_interval=ctx.config.sidebar_notify_interval,
        start_url=ctx.config.start_url,
        show_scrollbar=ctx.config.sidebar_show_scrollbar,
        sidebar_update_interval=ctx.config.sidebar_update_interval,
        kiosk=False,
    )


def ajax_snapin(ctx: PageContext) -> None:
    """Renders and returns the contents of the requested sidebar snapin(s) in JSON format"""
    response.set_content_type("application/json")
    user_config = UserSidebarConfig(
        user,
        ctx.config.sidebar,
        ctx.user_permissions,
    )

    snapin_id = request.var("name")
    snapin_ids = (
        [snapin_id] if snapin_id else request.get_str_input_mandatory("names", "").split(",")
    )
    dead_sites_before = (
        frozenset(sites.live().dead_sites())
        if any(
            snapin.snapin_type.cache_rendered_content()
            for snapin in user_config.snapins
            if snapin.snapin_type.type_name() in snapin_ids
        )
        else frozenset[SiteId]()
    )

    use_cached = request.var("cached") != "0"
    snapin_code: list[str | None] = []
    for snapin_id in snapin_ids:
        try:
            snapin_instance = user_config.get_snapin(snapin_id).snapin_type()
        except KeyError:
            continue  # Skip not existing snapins

        if not snapin_instance.may_see(ctx.user_permissions):
            continue

        if isinstance(snapin_instance, VueSidebarSnapin):
            snapin_code.append("")
            continue

        # When restart snapins are about to be refreshed, only render
        # them, when the core has been restarted after their initial
        # rendering
        if not snapin_instance.refresh_regularly() and snapin_instance.refresh_on_restart():
            since = request.get_float_input_mandatory("since", 0)
            newest = since
            for site in sites.states().values():
                newest = max(newest, site.get("program_start", 0))
            if newest <= since:
                # no restart
                snapin_code.append("")
                continue

        if snapin_instance.cache_rendered_content():
            # Another request is rendering it: null leaves the client's content unchanged and
            # tells it to ask again, unlike the "" of an unchanged restart snap-in.
            snapin_code.append(
                SnapinCache.for_logged_in_user(ctx.config).render(
                    snapin_id,
                    functools.partial(
                        _render_cacheable_snapin, snapin_instance, ctx.config, dead_sites_before
                    ),
                    use_cached=use_cached,
                    variant=snapin_instance.cache_variant(),
                )
            )
        else:
            snapin_code.append(_render_snapin(snapin_instance, ctx.config).content)

    response.set_data(json.dumps(snapin_code))


def _render_snapin(snapin_instance: SidebarSnapin, config: Config) -> RenderedSnapin:
    with output_funnel.plugged():
        try:
            snapin_instance.show(config)
        except Exception as e:
            write_snapin_exception(e)
            e_message = _("Exception during element refresh (element '%(type_name)s')") % {
                "type_name": snapin_instance.type_name()
            }
            logger.error(
                "%(url)s %(message)s: %(traceback)s",
                {
                    "url": request.requested_url,
                    "message": e_message,
                    "traceback": traceback.format_exc(),
                },
            )
            return RenderedSnapin(content=output_funnel.drain(), failed=True)
        return RenderedSnapin(content=output_funnel.drain(), failed=False)


@dataclass(frozen=True)
class _SnapinComponentError:
    content: str


def _build_snapin_component(
    snapin_instance: VueSidebarSnapin, config: Config
) -> SidebarSnapinComponent | _SnapinComponentError:
    try:
        return snapin_instance.component(config)
    except Exception as e:
        with output_funnel.plugged():
            write_snapin_exception(e)
            e_message = _("Exception while collecting the data of element '%(type_name)s'") % {
                "type_name": snapin_instance.type_name()
            }
            logger.error(
                "%(url)s %(message)s: %(traceback)s",
                {
                    "url": request.requested_url,
                    "message": e_message,
                    "traceback": traceback.format_exc(),
                },
            )
            return _SnapinComponentError(content=output_funnel.drain())


def _render_cacheable_snapin(
    snapin_instance: SidebarSnapin, config: Config, dead_sites_before: frozenset[SiteId]
) -> RenderedSnapin:
    rendered = _render_snapin(snapin_instance, config)
    return RenderedSnapin(
        content=rendered.content,
        failed=rendered.failed
        or snapin_instance.rendered_incompletely
        or bool(set(sites.live().dead_sites()) - dead_sites_before),
    )


class AjaxFoldSnapin(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        check_csrf_token(session, request, i18n=_)
        response.set_content_type("application/json")
        user_config = UserSidebarConfig(
            user,
            ctx.config.sidebar,
            ctx.user_permissions,
        )
        user_config.folded = request.var("fold") == "yes"
        user_config.save()
        return None


class AjaxOpenCloseSnapin(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        check_csrf_token(session, request, i18n=_)
        response.set_content_type("application/json")
        if not user.may("general.configure_sidebar"):
            return None

        snapin_id = request.var("name")
        if snapin_id is None:
            return None

        state = request.var("state")
        if state not in [
            SnapinVisibility.OPEN.value,
            SnapinVisibility.CLOSED.value,
            "off",
        ]:
            raise MKUserError("state", "Invalid state: %s" % state)

        user_config = UserSidebarConfig(
            user,
            ctx.config.sidebar,
            ctx.user_permissions,
        )

        try:
            snapin = user_config.get_snapin(snapin_id)
        except KeyError:
            return None

        if state == "off":
            user_config.remove_snapin(snapin)
        else:
            snapin.visible = SnapinVisibility(state)

        user_config.save()
        return None


def move_snapin(ctx: PageContext) -> None:
    response.set_content_type("application/json")
    if not user.may("general.configure_sidebar"):
        return

    snapin_id = request.var("name")
    if snapin_id is None:
        return

    user_config = UserSidebarConfig(
        user,
        ctx.config.sidebar,
        ctx.user_permissions,
    )

    try:
        snapin = user_config.get_snapin(snapin_id)
    except KeyError:
        return

    before_id = request.var("before")
    before_snapin: UserSidebarSnapin | None = None
    if before_id:
        with contextlib.suppress(KeyError):
            before_snapin = user_config.get_snapin(before_id)

    user_config.move_snapin_before(snapin, before_snapin)
    user_config.save()
    return


# .
#   .--Add Snapin----------------------------------------------------------.
#   |           _       _     _   ____                    _                |
#   |          / \   __| | __| | / ___| _ __   __ _ _ __ (_)_ __           |
#   |         / _ \ / _` |/ _` | \___ \| '_ \ / _` | '_ \| | '_ \          |
#   |        / ___ \ (_| | (_| |  ___) | | | | (_| | |_) | | | | |         |
#   |       /_/   \_\__,_|\__,_| |____/|_| |_|\__,_| .__/|_|_| |_|         |
#   |                                              |_|                     |
#   '----------------------------------------------------------------------'


def _used_snapins(config: Config, user_permissions: UserPermissions) -> list[Any]:
    user_config = UserSidebarConfig(user, config.sidebar, user_permissions)
    return [snapin.snapin_type.type_name() for snapin in user_config.snapins]


class AjaxGetAvialableSnapins(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        used_snapins = _used_snapins(ctx.config, ctx.user_permissions)

        def get_snapin_content(name: str) -> str:
            with output_funnel.plugged():
                try:
                    snapin = UserSidebarSnapin.from_snapin_type_id(name)
                    html.open_div(class_=["sidebar-add-sidebar-snapin__preview-content"])
                    snapin.snapin_type().show(ctx.config)
                    html.close_div()
                except Exception as e:
                    write_snapin_exception(e)
                    e_message = _("Exception during element refresh (element '%(name)s')") % {
                        "name": name
                    }
                    logger.error(
                        "%(url)s %(message)s: %(traceback)s",
                        {
                            "url": request.requested_url,
                            "message": e_message,
                            "traceback": traceback.format_exc(),
                        },
                    )
                return output_funnel.drain()

        def build_snapin_config(
            name: str, snapin_class: type[SidebarSnapin]
        ) -> SidebarSnapinConfig:
            snapin_instance = snapin_class()
            component: SidebarSnapinComponent | _SnapinComponentError | None
            if isinstance(snapin_instance, VueSidebarSnapin):
                component = _build_snapin_component(snapin_instance, ctx.config)
                content = (
                    component.content if isinstance(component, _SnapinComponentError) else None
                )
            else:
                component = None
                content = get_snapin_content(name)
            return SidebarSnapinConfig(
                name=name,
                title=snapin_class.title(),
                refresh_on_restart=snapin_class.refresh_on_restart(),
                refresh_regularly=snapin_class.refresh_regularly(),
                has_show_more_items=snapin_class.has_show_more_items(),
                open=True,
                show_more_active=user.get_show_more_setting("sidebar_snapin_%s" % name),
                content=content,
                description=escape_text(snapin_class.description(), escape_links=True),
                component=component if isinstance(component, SidebarSnapinComponent) else None,
            )

        return [
            asdict(build_snapin_config(name, snapin_class))
            for name, snapin_class in sorted(all_snapins().items())
            if name not in used_snapins and snapin_class.may_see(ctx.user_permissions)
        ]


class AjaxAddSnapin(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        check_csrf_token(session, request, i18n=_)
        if not user.may("general.configure_sidebar"):
            raise MKGeneralException(_("You are not allowed to change the sidebar."))

        addname = request.var("name")

        if addname is None or addname not in all_snapins():
            raise MKUserError(None, _("Invalid sidebar element %(addname)s") % {"addname": addname})

        if addname in _used_snapins(ctx.config, ctx.user_permissions):
            raise MKUserError(
                None, _("Element %(addname)s is already enabled") % {"addname": addname}
            )

        user_config = UserSidebarConfig(user, ctx.config.sidebar, ctx.user_permissions)
        snapin = UserSidebarSnapin.from_snapin_type_id(addname)
        user_config.add_snapin(snapin)
        user_config.save()

        snapin_instance = snapin.snapin_type()
        if isinstance(snapin_instance, VueSidebarSnapin):
            match _build_snapin_component(snapin_instance, ctx.config):
                case _SnapinComponentError(content=error):
                    return {"name": addname, "url": None, "content": error, "component": None}
                case component:
                    return {
                        "name": addname,
                        "url": None,
                        "content": "",
                        "component": asdict(component),
                    }

        with output_funnel.plugged():
            try:
                url = snapin_instance.show(ctx.config)
            finally:
                snapin_code = output_funnel.drain()

        return {
            "name": addname,
            "url": url,
            "content": snapin_code,
        }


# TODO: This is snapin specific. Move this handler to the snapin file
def ajax_set_snapin_site(ctx: PageContext) -> None:
    response.set_content_type("application/json")
    ident = ctx.request.var("ident")
    if ident not in all_snapins():
        raise MKUserError(None, _("Invalid ident"))

    site = ctx.request.var("site")
    site_choices = dict([(SiteId(""), _("All sites"))] + get_configured_site_choices())

    if site not in site_choices:
        raise MKUserError(None, _("Invalid site"))

    snapin_sites = user.load_file("sidebar_sites", {}, lock=True)
    snapin_sites[ident] = site
    user.save_file("sidebar_sites", snapin_sites)
