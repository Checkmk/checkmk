#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Main menu processing

Cares about the main navigation of our GUI. This is a) the small sidebar and b) the main menu
"""

from contextlib import nullcontext
from dataclasses import asdict
from typing import NamedTuple, override, TypedDict

from cmk.ccc.exceptions import MKGeneralException
from cmk.gui import message
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKAuthException, MKUserError
from cmk.gui.htmllib.generator import HTMLWriter
from cmk.gui.htmllib.html import html
from cmk.gui.http import request, response
from cmk.gui.i18n import _, ungettext
from cmk.gui.logged_in import user
from cmk.gui.main_menu import any_show_more_items, main_menu_registry
from cmk.gui.main_menu_types import (
    MainMenu,
    MainMenuData,
    MainMenuItem,
    MainMenuTopic,
    MainMenuTopicSegment,
    MainMenuVueApp,
    RenderTopics,
    RenderVueApp,
    RunJavaScript,
)
from cmk.gui.pages import AjaxPage, PageContext, PageResult
from cmk.gui.product_usage_analytics_popup import render_product_usage_analytics_popup
from cmk.gui.search_menu import UnifiedSearchMainMenuData
from cmk.gui.theme.current_theme import theme
from cmk.gui.type_defs import DynamicIcon, DynamicIconName, IconNames, IconSizes, StaticIcon
from cmk.gui.user_sites import activation_sites
from cmk.gui.userdb.store import load_custom_attr
from cmk.gui.utils import validate_uuid_str
from cmk.gui.utils.csrf_token import check_csrf_token
from cmk.gui.utils.html import HTML
from cmk.gui.utils.loading_transition import loading_transition
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.popups import MethodInline
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.activate_changes import ActivateChanges
from cmk.gui.watolib.mode import mode_url
from cmk.gui.werks import may_acknowledge, num_unacknowledged_incompatible_werks
from cmk.shared_typing.unified_search import Provider, ProviderName, Providers


class MainMenuPopupTrigger(NamedTuple):
    name: str
    title: str
    icon: DynamicIcon
    sort_index: int
    onopen: str | None
    onclick: str | None = None


def render_direct_link_instead_of_changes_slideout(popup_trigger: MainMenuPopupTrigger) -> None:
    """Renders a direct link to the activate changes page instead of the 'Changes' slideout"""

    html.open_li()

    icon_content = html.render_dynamic_icon(popup_trigger.icon, size=IconSizes.xlarge)
    if not user.get_attribute("nav_hide_icons_title"):
        icon_content += HTMLWriter.render_div(popup_trigger.title)

    html.open_div(
        class_=["popup_trigger", popup_trigger.name],
        id_="popup_trigger_main_menu_changes",
    )
    html.a(
        icon_content,
        href=mode_url("changelog"),
        target="main",
        class_="popup_trigger",
    )
    html.close_div()
    html.close_li()


class MainMenuRenderer:
    """Renders the main navigation sidebar"""

    def show(self, user_permissions: UserPermissions) -> None:
        html.open_ul(id_="main_menu")

        popup_triggers, search_item = self._get_main_menu_popup_triggers(user_permissions)
        if search_item is not None:
            self._set_search_config(search_item, popup_triggers)
        self._show_main_menu_content(user_permissions, popup_triggers)
        render_product_usage_analytics_popup(
            active_config=active_config, user=user, request=request, response=response
        )
        html.close_ul()

    def _set_search_config(
        self, search_item: RenderVueApp, popup_triggers: list[MainMenuPopupTrigger]
    ) -> None:
        vue_app = search_item.vue_app

        if callable(vue_app.data):
            vue_app.data = vue_app.data(request)

        for popup_trigger in popup_triggers:
            self._add_unified_searchprovider(vue_app, popup_trigger)

    def _add_unified_searchprovider(
        self, vue_app: MainMenuVueApp, trigger: MainMenuPopupTrigger
    ) -> None:
        match trigger.name:
            case ProviderName.monitoring | ProviderName.customize | ProviderName.setup:
                vue_app.data = self._modify_unified_search_props(
                    vue_app.data(request) if callable(vue_app.data) else vue_app.data,
                    trigger.name,
                    Provider(active=True, sort=trigger.sort_index),
                )
            case _:
                pass

    def _modify_unified_search_props(
        self,
        data: UnifiedSearchMainMenuData | MainMenuData,
        provider_name: ProviderName,
        provider: Provider,
    ) -> UnifiedSearchMainMenuData:
        assert isinstance(data, UnifiedSearchMainMenuData)
        return UnifiedSearchMainMenuData(
            user_id=data.user_id,
            edition=data.edition,
            icons_per_item=data.icons_per_item,
            providers=Providers(
                monitoring=provider
                if provider_name == ProviderName.monitoring
                else data.providers.monitoring,
                setup=provider if provider_name == ProviderName.setup else data.providers.setup,
                customize=provider
                if provider_name == ProviderName.customize
                else data.providers.customize,
            ),
        )

    def _show_main_menu_content(
        self, user_permissions: UserPermissions, popup_triggers: list[MainMenuPopupTrigger]
    ) -> None:
        for popup_trigger in popup_triggers:
            # TODO: those active icons should be defined explicitly in the MainMenuPopupTrigger
            if isinstance(popup_trigger.icon, dict):
                active_icon: DynamicIcon = {
                    "icon": DynamicIconName(popup_trigger.icon["icon"] + "_active"),
                    "emblem": popup_trigger.icon["emblem"],
                }
            else:
                active_icon = DynamicIconName(popup_trigger.icon + "_active")

            if (onclick := popup_trigger.onclick) is not None:
                html.open_li()
                html.open_div(
                    class_=["popup_trigger", popup_trigger.name],
                    id_=f"popup_trigger_main_menu_{popup_trigger.name}",
                )
                html.a(
                    self._get_popup_trigger_content(active_icon, popup_trigger),
                    href="javascript:void(0);",
                    class_="popup_trigger",
                    onclick=onclick,
                )
                html.close_div()
                html.close_li()
                continue

            if (
                user.id is not None
                and popup_trigger.name == "changes"
                and load_custom_attr(
                    user_id=user.id,
                    key="navbar_changes_action",
                    parser=lambda x: None if x == "None" else x,
                )
                == "full_page"
            ):
                render_direct_link_instead_of_changes_slideout(popup_trigger)
                continue

            html.open_li()
            html.popup_trigger(
                (self._get_popup_trigger_content(active_icon, popup_trigger)),
                ident="main_menu_" + popup_trigger.name,
                method=MethodInline(self._get_main_menu_content(popup_trigger, user_permissions)),
                cssclass=[popup_trigger.name],
                popup_group=None,
                onopen=popup_trigger.onopen,
            )
            html.div(
                "",
                id_="popup_shadow",
                onclick="cmk.popup_menu.close_popup()",
                class_="min" if user.get_attribute("nav_hide_icons_title") else None,
            )
            html.close_li()

    def _get_popup_trigger_content(
        self, active_icon: DynamicIcon, popup_trigger: MainMenuPopupTrigger
    ) -> HTML:
        content = html.render_dynamic_icon(
            popup_trigger.icon, size=IconSizes.xlarge
        ) + html.render_dynamic_icon(active_icon, size=IconSizes.xlarge, css_classes=["active"])

        if not user.get_attribute("nav_hide_icons_title"):
            content += HTMLWriter.render_div(popup_trigger.title)

        return content

    def _get_main_menu_popup_triggers(
        self, user_permissions: UserPermissions
    ) -> tuple[list[MainMenuPopupTrigger], RenderVueApp | None]:
        items: list[MainMenuPopupTrigger] = []
        search_item: RenderVueApp | None = None
        for menu in sorted(main_menu_registry.values(), key=lambda g: g.sort_index):
            if menu.name == "search" and isinstance(menu.action, RenderVueApp):
                search_item = menu.action

            if isinstance(menu.action, RenderTopics) and not menu.action.topics(user_permissions):
                continue  # Hide e.g. Setup menu when user is not permitted to see a single topic

            if menu.hide():
                continue

            onopen = (
                ";".join([menu.onopen or "", (menu.search.onopen if menu.search else "")])
                if any([menu.onopen, menu.search])
                else None
            )

            if isinstance(menu.icon, StaticIcon):
                dynamic_icon = DynamicIconName(menu.icon.icon.value)
                if menu.icon.emblem is not None:
                    icon: DynamicIcon = {"icon": dynamic_icon, "emblem": menu.icon.emblem}
                else:
                    icon = dynamic_icon
            else:
                icon = menu.icon
            items.append(
                MainMenuPopupTrigger(
                    name=menu.name,
                    title=str(menu.title),
                    icon=icon,
                    sort_index=menu.sort_index,
                    onopen=onopen,
                    onclick=(
                        menu.action.onclick if isinstance(menu.action, RunJavaScript) else None
                    ),
                )
            )
        return items, search_item

    def _get_main_menu_content(
        self, popup_trigger: MainMenuPopupTrigger, user_permissions: UserPermissions
    ) -> str:
        with output_funnel.plugged():
            menu = main_menu_registry[popup_trigger.name]
            action = menu.action
            classes = ["fullscreen-popup" if isinstance(action, RenderVueApp) else "popup_menu"]

            if user.get_attribute("nav_hide_icons_title"):
                classes.append("min")

            html.open_div(
                id_="popup_menu_%s" % popup_trigger.name,
                class_=[
                    "popup_menu_handler",
                ]
                + classes,
            )
            match action:
                case RenderVueApp(vue_app=vue_app):
                    html.vue_component(
                        component_name=vue_app.name,
                        data=asdict(
                            vue_app.data(request) if callable(vue_app.data) else vue_app.data
                        ),
                    )
                case RenderTopics():
                    MainMenuPopupRenderer().show(menu, action, user_permissions)
                case RunJavaScript():
                    raise RuntimeError(
                        f"Main menu '{menu.name}' runs JavaScript and has no popup content"
                    )
            html.close_div()
            return output_funnel.drain()


def ajax_message_read(ctx: PageContext) -> None:
    check_csrf_token()
    response.set_content_type("application/json")
    try:
        message.delete_gui_message(request.get_str_input_mandatory("id"))
        html.write_text_permissive("OK")
    except Exception:
        if ctx.config.debug:
            raise
        html.write_text_permissive("ERROR")


class PageAjaxSidebarChangesMenu(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        # Every sidebar polls this page, so answer with 0 rather than an error to everyone else.
        if not (user.may("wato.activate") or user.may("wato.see_pending_changes")):
            return {"number_of_pending_changes": 0}
        return {
            "number_of_pending_changes": ActivateChanges.get_number_of_pending_changes(
                sites=list(activation_sites(ctx.config.sites)),
                count_limit=10,
            )
        }


class PageAjaxSitesAndChanges(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        """Return all data required to render the "Quick activation of changes" slideout.

        Accepts an optional ``activation_id`` query parameter (UUID). When present, the
        live temporary activation state files are consulted first to reflect an in-progress
        activation. If those files are absent or incomplete, or the parameter is omitted,
        falls back to the persisted state of the last completed activation.

        Returns:
            A dict (serialized :class:`~cmk.shared_typing.changes.SitesAndChanges`)
            containing per-site status, the list of pending changes, and any
            licensing information.

        Raises:
            MKAuthException: If the user may neither activate nor see pending changes.
            MKUserError: If ``activation_id`` is present but not a valid UUID string.
        """
        if not (user.may("wato.activate") or user.may("wato.see_pending_changes")):
            raise MKAuthException(_("You are not allowed to see the pending changes"))
        # validate_uuid_str rejects non-UUID strings; the value is used to
        # construct file paths so validation guards against path traversal.
        raw_activation_id = ctx.request.get_ascii_input("activation_id")
        if raw_activation_id is None:
            activation_id = None
        elif validate_uuid_str(raw_activation_id) is None:
            raise MKUserError("activation_id", _("Invalid activation_id"))
        else:
            activation_id = raw_activation_id
        return asdict(
            ActivateChanges().get_all_data_required_for_activation_popout(
                ctx.config.sites, activation_id
            )
        )


class PopUpMessage(TypedDict):
    id: str
    text: str


class PageAjaxSidebarGetMessages(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        popup_msg: list[PopUpMessage] = []
        hint_msg: int = 0

        for msg in message.get_gui_messages():
            if "gui_hint" in msg["methods"] and not msg.get("acknowledged"):
                hint_msg += 1
            if "gui_popup" in msg["methods"]:
                popup_msg.append(PopUpMessage(id=msg["id"], text=msg["text"]["content"]))

        return {
            "popup_messages": popup_msg,
            "hint_messages": {
                "title": _("User message"),
                "text": _("new"),
                "count": hint_msg,
            },
        }


class PageAjaxSidebarGetUnackIncompWerks(AjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        if not may_acknowledge():
            raise MKAuthException(_("You are not allowed to acknowlegde Werks"))

        num_unack_werks = num_unacknowledged_incompatible_werks()
        tooltip_text = (
            ungettext(
                "%d unacknowledged incompatible Werk",
                "%d unacknowledged incompatible Werks",
                num_unack_werks,
            )
            % num_unack_werks
        )

        return {
            "count": num_unack_werks,
            "text": _("%d open incompatible werks") % num_unack_werks,
            "tooltip": tooltip_text,
        }


class MainMenuPopupRenderer:
    """Renders the content of the main menu popups"""

    def show(self, menu: MainMenu, action: RenderTopics, user_permissions: UserPermissions) -> None:
        more_id = "main_menu_" + menu.name

        show_more = user.get_show_more_setting(more_id)
        html.open_div(id_=more_id, class_=["main_menu", "more" if show_more else "less"])
        hide_entries_js = "cmk.popup_menu.main_menu_hide_entries('%s')" % more_id

        html.open_div(class_="navigation_bar")
        html.open_div(class_="search_bar")
        if menu.search:
            menu.search.show_search_field()
        html.close_div()
        if action.info_line:
            html.span(action.info_line(), id_="info_line_%s" % menu.name, class_="info_line")
        topics = action.topics(user_permissions)
        if any_show_more_items(topics):
            html.open_div()
            html.more_button(
                id_=more_id,
                dom_levels_up=3,
                additional_js=hide_entries_js,
                with_text=True,
            )
            html.close_div()
        html.close_div()
        html.open_div(class_="content inner", id="content_inner_%s" % menu.name)
        for topic in topics:
            if not topic.entries:
                continue
            self._show_topic(topic, menu.name)
        html.close_div()
        html.close_div()
        html.javascript(hide_entries_js)
        html.javascript("cmk.popup_menu.initialize_main_menus();")
        html.open_div(class_="content inner", id="content_inner_%s_search" % menu.name)
        html.close_div()

    def _get_topic_id(self, menu_id: str, topic_title: str) -> str:
        return "_".join(
            [
                menu_id,
                "topic",
                "".join(c.lower() for c in topic_title if not c.isspace()),
            ]
        )

    def _show_topic(
        self,
        topic: MainMenuTopic | MainMenuTopicSegment,
        menu_id: str,
    ) -> None:
        show_more = all(i.is_show_more for i in topic.entries)
        topic_id = self._get_topic_id(menu_id, topic.title)
        is_multilevel: bool = isinstance(topic, MainMenuTopicSegment) and topic.mode == "multilevel"

        html.open_div(
            id_=topic_id,
            class_=["topic"]
            + (["show_more_mode"] if show_more else [])
            + (["multilevel_topic_segment"] if is_multilevel else []),
            **{"data-max-entries": "%d" % topic.max_entries},
        )

        self._show_topic_title(menu_id, topic_id, topic)
        multilevel_topics: list[MainMenuTopicSegment] = self._show_items(menu_id, topic_id, topic)
        html.close_div()

        for multilevel_topic in multilevel_topics:
            self._show_topic(multilevel_topic, menu_id)

    def _show_topic_title(
        self,
        menu_id: str,
        topic_id: str,
        topic: MainMenuTopic | MainMenuTopicSegment,
    ) -> None:
        html.open_h2()
        html.open_a(
            class_="collapse_topic",
            href=None,
            onclick="cmk.popup_menu.main_menu_collapse_topic('%s')" % topic_id,
        )
        html.static_icon(
            icon=StaticIcon(IconNames.collapse_arrow),
            size=IconSizes.xlarge,
            title=(
                _("Show all %s topics") % menu_id
                if isinstance(topic, MainMenuTopic)
                else _("Close topic segment %s") % topic.title
            ),
        )
        html.close_a()
        if not user.get_attribute("icons_per_item") and topic.icon:
            if isinstance(topic.icon, StaticIcon):
                html.static_icon(topic.icon, size=IconSizes.xlarge)
            else:
                html.dynamic_icon(topic.icon, size=IconSizes.xlarge, theme=theme)
        html.span(topic.title)
        html.close_h2()

    def _show_items(
        self, menu_id: str, topic_id: str, topic: MainMenuTopic | MainMenuTopicSegment
    ) -> list[MainMenuTopicSegment]:
        html.open_ul()
        multilevel_topics: list[MainMenuTopicSegment] = []
        for entry in sorted(topic.entries, key=lambda g: g.sort_index):
            if isinstance(entry, MainMenuTopicSegment):
                if entry.mode == "multilevel":
                    self._show_multilevel_item(entry, menu_id)
                    multilevel_topics.append(entry)
                elif entry.mode == "indented":
                    self._show_indented_topic_segment(entry)
                else:
                    raise MKGeneralException(
                        f"Main menu entry.mode '{entry.mode}' is not implemented"
                    )
            else:
                self._show_item(entry)
        html.open_li(class_="show_all_items")
        html.open_a(
            href=None,
            onclick="cmk.popup_menu.main_menu_show_all_items('%s')" % topic_id,
        )
        if user.get_attribute("icons_per_item"):
            html.static_icon(StaticIcon(IconNames.trans))
        html.write_text_permissive(_("Show all"))
        html.close_a()
        html.close_li()
        html.close_ul()

        return multilevel_topics

    def _show_multilevel_item(self, multilevel_topic: MainMenuTopicSegment, menu_id: str) -> None:
        multilevel_topic_id = self._get_topic_id(menu_id, multilevel_topic.title)
        html.open_li(class_="multilevel_item")
        html.open_a(
            href="javascript:void(0);",
            onclick="""
cmk.popup_menu.main_menu_show_all_items('%s');
oncontextmenu = e => e.preventDefault();"""
            % multilevel_topic_id,
            title=_("Show entries for %s") % multilevel_topic.title,
        )
        if user.get_attribute("icons_per_item"):
            icon = multilevel_topic.icon or StaticIcon(IconNames.dash)
            if isinstance(icon, StaticIcon):
                html.static_icon(icon)
            else:
                html.dynamic_icon(icon)
        html.open_span()
        self._show_item_title(multilevel_topic)
        html.close_span()
        html.img(
            src=theme.detect_icon_path("tree_closed", "icon_"),
        )
        html.close_a()
        html.close_li()

    def _show_indented_topic_segment(self, topic_segment: MainMenuTopicSegment) -> None:
        html.open_ul(
            class_="indented_topic_segment"
            + (" show_more_mode" if topic_segment.is_show_more else "")
        )
        html.span(topic_segment.title)
        for item in sorted(topic_segment.entries, key=lambda g: g.sort_index):
            # We only allow for one level of indentation so far
            assert isinstance(item, MainMenuItem)
            self._show_item(item)
        html.close_ul()

    def _show_item(self, item: MainMenuItem) -> None:
        with (
            loading_transition(template=item.loading_transition, title=item.title)
            if item.loading_transition
            else nullcontext()
        ):
            html.open_li(class_="show_more_mode" if item.is_show_more else None)
            html.open_a(
                href=item.url,
                target=item.target,
                onclick="cmk.popup_menu.close_popup()",
            )
            if user.get_attribute("icons_per_item"):
                icon = item.icon or StaticIcon(IconNames.dash)
                if isinstance(icon, StaticIcon):
                    html.static_icon(icon)
                else:
                    html.dynamic_icon(icon, theme=theme)
            self._show_item_title(item)
            html.close_a()
            html.close_li()

    def _show_item_title(self, item: MainMenuItem | MainMenuTopicSegment) -> None:
        item_title: HTML | str = item.title
        if isinstance(item, MainMenuTopicSegment) or not item.button_title:
            html.write_text_permissive(item_title)
            return
        html.span(item.title)
        html.button(item.name, item.button_title)
