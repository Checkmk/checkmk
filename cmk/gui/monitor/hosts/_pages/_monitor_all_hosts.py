#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from dataclasses import asdict
from typing import override

from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition as ProductEdition
from cmk.ccc.version import edition
from cmk.gui import sites
from cmk.gui.breadcrumb import Breadcrumb, BreadcrumbItem, make_topic_breadcrumb
from cmk.gui.header import make_header
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _, _l
from cmk.gui.logged_in import user
from cmk.gui.main_menu import main_menu_registry
from cmk.gui.monitor.command import (
    acknowledge_defaults,
    acknowledge_presets_url,
    downtime_presets,
    downtime_presets_url,
    DowntimeRecurrences,
    host_setup_links,
    HOST_SUPPORTED_ACTIONS,
    MonitorCommands,
    notification_rules_url,
)
from cmk.gui.monitor.export import EXPORT_EVENT, MonitorReportExportMenu
from cmk.gui.monitor.legacy_context import (
    FilterTitleLookup,
    read_dropped_filter_titles,
    read_unapplied_filter_titles,
)
from cmk.gui.monitor.shared import any_custom_icons
from cmk.gui.page_menu import (
    make_simple_link,
    PageMenu,
    PageMenuDropdown,
    PageMenuEntry,
    PageMenuTopic,
)
from cmk.gui.pages import Page, PageContext
from cmk.gui.pagetypes import PagetypeTopics
from cmk.gui.top_heading import requested_drill_up
from cmk.gui.type_defs import Visual
from cmk.gui.user_sites import sorted_sites
from cmk.shared_typing.monitoring.all_hosts import (
    AcknowledgeDefaults,
    DowntimePreset,
    DowntimeRecurrence,
    DowntimeUntilKeyword,
    Edition,
    HostActionIdent,
    MonitoringAction,
    MonitoringAllHostsApp,
    MonitoringPageLinkButton,
    RowLink,
    Site,
    UnappliedFilter,
)
from cmk.utils import paths
from cmk.web.utils.icons import DynamicIconName, IconNames, StaticIcon
from cmk.web.utils.urls import makeuri_contextless

from .._access import ALL_HOSTS_PERMISSION, LEGACY_ALL_HOSTS_VIEW_NAME
from .._api._list_hosts import LIMIT_TIERS
from .._impl import LiveStatusHostRepository

_PAGE_TITLE = _l("All hosts")


def monitor_all_hosts_visual_spec() -> Visual:
    return {
        "owner": UserId.builtin(),
        "description": "",
        "hidebutton": False,
        "public": True,
        "topic": "overview",
        "title": _PAGE_TITLE,
        "name": "monitor_all_hosts",
        "sort_index": 20,
        "is_show_more": False,
        "icon": DynamicIconName("folder"),
        "hidden": False,
        "single_infos": [],
        "context": {},
        "link_from": {},
        "add_context_to_title": True,
        "packaged": False,
        "main_menu_search_terms": [],
    }


class MonitorAllHostsPage(Page):
    def __init__(
        self,
        commands: MonitorCommands,
        recurrences: DowntimeRecurrences,
        teleport_target: str | None = None,
        *,
        look_up_filter_title: FilterTitleLookup,
    ) -> None:
        self._commands = commands
        self._recurrences = recurrences
        self._teleport_target = teleport_target
        self._look_up_filter_title = look_up_filter_title

    @override
    def page(self, ctx: PageContext) -> None:
        user.need_permission(ALL_HOSTS_PERMISSION)

        breadcrumb = _make_breadcrumb(ctx)

        make_header(
            html,
            title=str(_PAGE_TITLE),
            breadcrumb=breadcrumb,
            page_menu=_build_page_menu(breadcrumb),
            enable_main_page_scrollbar=False,
            debug=ctx.config.debug,
            lang=user.language,
            inject_js_profiling_code=ctx.config.inject_js_profiling_code,
            load_frontend_vue=ctx.config.load_frontend_vue,
            custom_style_sheet=ctx.config.custom_style_sheet,
            screenshotmode=ctx.config.screenshotmode,
            inline_help_as_text=user.inline_help_as_text,
            hide_suggestions=not user.get_tree_state("suggestions", "all", True),
            user_role_ids=user.role_ids,
            drill_up=requested_drill_up(ctx.request),
        )

        # The option states and durations the dialogs start from, as the settings the panes
        # link to have them.
        ack = acknowledge_defaults(ctx.config)

        html.vue_component(
            "cmk-monitoring-all-hosts",
            data=asdict(
                MonitoringAllHostsApp(
                    poll_interval_ms=ctx.config.view_option_refreshes[0] * 1000,
                    user_id=str(user.id),
                    site=str(omd_site()),
                    sites=[
                        Site(id=str(site_id), alias=alias)
                        for site_id, alias in sorted_sites(ctx.config.sites, user)
                    ],
                    edition=Edition(edition(paths.omd_root).short),
                    header_teleport_target=self._teleport_target,
                    export_event=EXPORT_EVENT,
                    actions=[
                        MonitoringAction(
                            ident=HostActionIdent(command.ident),
                            title=str(command.title),
                            icon=command.icon,
                        )
                        for command in self._commands.permitted_actions(
                            user, "host", HOST_SUPPORTED_ACTIONS
                        )
                    ],
                    downtime_recurrences=[
                        DowntimeRecurrence(recur=recurrence.recur, title=recurrence.title)
                        for recurrence in self._recurrences.offered()
                    ],
                    links=[
                        RowLink(ident=link.ident, title=link.title, icon=link.icon, url=link.url)
                        for link in host_setup_links(ctx.config, user)
                    ],
                    may_ignore_hard_limit=user.may("general.ignore_hard_limit"),
                    limit_tiers=list(LIMIT_TIERS),
                    acknowledge_presets_url=acknowledge_presets_url(ctx.config),
                    acknowledge_defaults=AcknowledgeDefaults(
                        sticky=ack.sticky,
                        persistent=ack.persistent,
                        notify=ack.notify,
                        expire_seconds=ack.expire_seconds,
                    ),
                    downtime_presets=[
                        DowntimePreset(
                            title=preset.title,
                            # A span stays a number; a keyword becomes the generated enum.
                            end=(
                                preset.end
                                if isinstance(preset.end, int)
                                else DowntimeUntilKeyword(preset.end)
                            ),
                        )
                        for preset in downtime_presets(ctx.config)
                    ],
                    notification_rules_url=notification_rules_url(ctx.config),
                    downtime_presets_url=downtime_presets_url(ctx.config),
                    show_relations=LiveStatusHostRepository(
                        connection=sites.live()
                    ).has_any_relations(),
                    show_indicators=any_custom_icons(sites.live(), "host"),
                    legacy_view_button=MonitoringPageLinkButton(
                        url=makeuri_contextless(
                            ctx.request,
                            vars_=[("view_name", LEGACY_ALL_HOSTS_VIEW_NAME)],
                            filename="view.py",
                        ),
                        title=_("Return to classic view"),
                    ),
                    unapplied_filters=[
                        UnappliedFilter(id=name, title=title)
                        for name, title in read_unapplied_filter_titles(
                            ctx.request, self._look_up_filter_title
                        )
                    ],
                    dropped_filters=[
                        UnappliedFilter(id=name, title=title)
                        for name, title in read_dropped_filter_titles(
                            ctx.request, self._look_up_filter_title
                        )
                    ],
                )
            ),
        )

        html.footer()


def _make_breadcrumb(ctx: PageContext) -> Breadcrumb:
    breadcrumb = make_topic_breadcrumb(
        main_menu_registry.menu_monitoring(),
        PagetypeTopics.get_topic("overview", ctx.user_permissions).title(),
    )
    breadcrumb.append(
        BreadcrumbItem(
            title=_PAGE_TITLE,
            url=makeuri_contextless(request, [], filename="monitor_all_hosts.py"),
            id="monitor_all_hosts",
        )
    )
    return breadcrumb


def _availability_dropdowns() -> list[PageMenuDropdown]:
    if not user.may("general.see_availability"):
        return []

    availability_url = makeuri_contextless(
        request,
        [("view_name", LEGACY_ALL_HOSTS_VIEW_NAME), ("mode", "availability")],
        filename="view.py",
    )

    return [
        PageMenuDropdown(
            name="availability",
            title=_("Availability"),
            topics=[
                PageMenuTopic(
                    title=_("This view"),
                    entries=[
                        PageMenuEntry(
                            title=_("Availability"),
                            icon_name=StaticIcon(IconNames.availability),
                            item=make_simple_link(availability_url),
                            name="availability",
                            is_shortcut=False,
                            is_suggested=False,
                        )
                    ],
                )
            ],
        ),
    ]


def _build_page_menu(breadcrumb: Breadcrumb) -> PageMenu:
    menu = PageMenu(
        dropdowns=_availability_dropdowns()
        + MonitorReportExportMenu(
            instant_reports=edition(paths.omd_root) is not ProductEdition.COMMUNITY
        ).dropdowns(),
        breadcrumb=breadcrumb,
    )

    # PageMenu.__post_init__ appends "display" and "help" dropdowns automatically.
    # We remove "display" entirely, because the Vue app will own its display controls.
    # We keep "help" but strip the "inline_help" entry since this page has no
    # inline help content.
    menu.dropdowns = [d for d in menu.dropdowns if d.name != "display"]
    help_dropdown = menu["help"]
    for topic in help_dropdown.topics:
        topic.entries = [e for e in topic.entries if e.name != "inline_help"]

    return menu
