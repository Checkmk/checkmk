#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from collections.abc import Callable
from dataclasses import asdict
from typing import override
from urllib.parse import urlencode

from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.ccc.version import Edition as ProductEdition
from cmk.ccc.version import edition
from cmk.gui import sites
from cmk.gui.breadcrumb import Breadcrumb, BreadcrumbItem, make_topic_breadcrumb
from cmk.gui.config import Config
from cmk.gui.header import make_header
from cmk.gui.htmllib.html import html
from cmk.gui.i18n import _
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
    service_setup_links,
)
from cmk.gui.monitor.export import EXPORT_EVENT, MonitorReportExportMenu
from cmk.gui.monitor.hosts._pages._monitor_all_hosts import monitor_all_hosts_visual_spec
from cmk.gui.monitor.legacy_context import (
    FilterTitleLookup,
    read_dropped_filter_titles,
    read_unapplied_filter_titles,
)
from cmk.gui.monitor.services._access import HOST_SERVICES_PERMISSION, LEGACY_HOST_VIEW_NAME
from cmk.gui.monitor.services._ai_explain import ai_explain
from cmk.gui.monitor.services._api._limits import LIMIT_TIERS
from cmk.gui.monitor.services._page_menu import build_page_menu, HostMenus
from cmk.gui.monitor.services._supported_actions import SERVICE_SUPPORTED_ACTIONS
from cmk.gui.monitor.services.page_url import host_services_url
from cmk.gui.monitor.setup_folders import SetupFolderSource
from cmk.gui.monitor.shared import any_custom_icons
from cmk.gui.pages import Page, PageContext
from cmk.gui.pagetypes import PagetypeTopics
from cmk.gui.top_heading import requested_drill_up
from cmk.gui.utils.roles import UserPermissions
from cmk.shared_typing.monitoring.host_services import (
    AcknowledgeDefaults,
    DowntimePreset,
    DowntimeRecurrence,
    DowntimeUntilKeyword,
    Edition,
    HostActionIdent,
    MonitoringAction,
    MonitoringHostServicesApp,
    MonitoringPageLinkButton,
    RowLink,
    ServiceActionIdent,
    UnappliedFilter,
)
from cmk.utils import paths
from cmk.web.utils.urls import makeuri_contextless

_HOST_STATUS_VIEW_NAME = "hoststatus"
_ALL_HOSTS_PERMISSION = "view.allhosts"


def _row_links(
    config: Config, hostname: HostName, *, setup_access: Callable[[], bool]
) -> list[RowLink]:
    """The links a row offers on the service it shows.

    The host is the page, so it is part of the address already; the service is not, and travels as
    the `{service}` placeholder the listing resolves per row - the same shape the hosts listing
    uses for `{host}`. Setup restricts a host to the contact groups its permissions name, so a user
    allowed to edit rules may still be refused this host's parameters: `setup_access` says whether
    they may open it. It is asked last, as finding the host in Setup is the costly check.
    """
    if not (links := service_setup_links(config, user)) or not setup_access():
        return []
    return [
        RowLink(ident=link.ident, title=link.title, icon=link.icon, url=link.url_for(host=hostname))
        for link in links
    ]


class MonitorHostServicesPage(Page):
    def __init__(
        self,
        commands: MonitorCommands,
        recurrences: DowntimeRecurrences,
        host_menus: HostMenus,
        teleport_target: str | None = None,
        *,
        setup_folders: SetupFolderSource,
        look_up_filter_title: FilterTitleLookup,
    ) -> None:
        self._commands = commands
        self._recurrences = recurrences
        self._host_menus = host_menus
        self._teleport_target = teleport_target
        self._setup_folders = setup_folders
        self._look_up_filter_title = look_up_filter_title

    def _permitted_actions(self) -> list[MonitoringAction]:
        return [
            MonitoringAction(
                ident=ServiceActionIdent(command.ident),
                title=str(command.title),
                icon=command.icon,
            )
            for command in self._commands.permitted_actions(
                user, "service", SERVICE_SUPPORTED_ACTIONS
            )
        ]

    def _permitted_host_actions(self) -> list[MonitoringAction]:
        return [
            MonitoringAction(
                ident=HostActionIdent(command.ident),
                title=str(command.title),
                icon=command.icon,
            )
            for command in self._commands.permitted_actions(user, "host", HOST_SUPPORTED_ACTIONS)
        ]

    @override
    def page(self, ctx: PageContext) -> None:
        user.need_permission(HOST_SERVICES_PERMISSION)

        hostname = ctx.request.get_validated_type_input_mandatory(HostName, "host")
        site_id = SiteId(ctx.request.get_str_input_mandatory("site"))
        title = _("Services of host %(host)s") % {"host": hostname}

        host_url = _host_url(ctx, hostname, site_id)
        breadcrumb = _make_breadcrumb(ctx, hostname, site_id, host_url, ctx.user_permissions)

        make_header(
            html,
            title=str(title),
            breadcrumb=breadcrumb,
            page_menu=build_page_menu(
                host_menus=self._host_menus,
                hostname=hostname,
                site_id=site_id,
                breadcrumb=breadcrumb,
                export_dropdowns=MonitorReportExportMenu(
                    instant_reports=edition(paths.omd_root) is not ProductEdition.COMMUNITY
                ).dropdowns(),
            ),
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
            "cmk-monitoring-host-services",
            data=asdict(
                MonitoringHostServicesApp(
                    poll_interval_ms=ctx.config.view_option_refreshes[0] * 1000,
                    may_ignore_hard_limit=user.may("general.ignore_hard_limit"),
                    limit_tiers=list(LIMIT_TIERS),
                    host=hostname,
                    export_event=EXPORT_EVENT,
                    site=site_id,
                    host_url=host_url,
                    user_id=str(user.id),
                    edition=Edition(edition(paths.omd_root).short),
                    header_teleport_target=self._teleport_target,
                    ai_explain=ai_explain.is_enabled(),
                    actions=self._permitted_actions(),
                    downtime_recurrences=[
                        DowntimeRecurrence(recur=recurrence.recur, title=recurrence.title)
                        for recurrence in self._recurrences.offered()
                    ],
                    links=_row_links(
                        ctx.config,
                        hostname,
                        setup_access=lambda: self._setup_folders(ctx.config, user).may_read_host(
                            hostname, None
                        ),
                    ),
                    host_actions=self._permitted_host_actions(),
                    host_links=[
                        RowLink(ident=link.ident, title=link.title, icon=link.icon, url=link.url)
                        for link in host_setup_links(ctx.config, user)
                    ],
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
                    show_indicators=_any_custom_icons(site_id, hostname),
                    legacy_view_button=MonitoringPageLinkButton(
                        url=makeuri_contextless(
                            ctx.request,
                            [
                                ("view_name", LEGACY_HOST_VIEW_NAME),
                                ("host", hostname),
                                ("site", site_id),
                            ],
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

        ai_explain.render_listener()

        html.footer()


def _any_custom_icons(site_id: SiteId, hostname: HostName) -> bool:
    # Only the host's own site can know its services.
    with sites.only_sites(site_id):
        return any_custom_icons(sites.live(), "service", host_name=hostname)


def _host_url(ctx: PageContext, hostname: HostName, site_id: SiteId) -> str:
    """Where the host itself is shown: the all hosts listing with its panel open.

    The panel is named in the fragment, the way the listing writes it when a user
    opens one, so going up from a service lands on the host it belongs to rather
    than on a listing the user has to find it in again. A user who may not see
    that listing keeps the classic host status view.
    """
    if not user.may(_ALL_HOSTS_PERMISSION):
        return makeuri_contextless(
            ctx.request,
            [("view_name", _HOST_STATUS_VIEW_NAME), ("host", hostname), ("site", site_id)],
            filename="view.py",
        )
    panel = urlencode([("host", hostname), ("site", site_id)])
    return f"{makeuri_contextless(ctx.request, [], filename='monitor_all_hosts.py')}#{panel}"


def _make_breadcrumb(
    ctx: PageContext,
    hostname: HostName,
    site_id: SiteId,
    host_url: str,
    user_permissions: UserPermissions,
) -> Breadcrumb:
    breadcrumb = make_topic_breadcrumb(
        main_menu_registry.menu_monitoring(),
        PagetypeTopics.get_topic("overview", user_permissions).title(),
    )
    if user.may(_ALL_HOSTS_PERMISSION):
        breadcrumb.append(
            BreadcrumbItem(
                title=str(monitor_all_hosts_visual_spec()["title"]),
                url=makeuri_contextless(ctx.request, [], filename="monitor_all_hosts.py"),
                id="monitor_all_hosts",
            )
        )
    breadcrumb.append(
        BreadcrumbItem(
            title=hostname,
            url=host_url,
            id=None,
        )
    )
    breadcrumb.append(
        BreadcrumbItem(
            title=_("Services of host"),
            url=host_services_url(ctx.request, host_name=hostname, site_id=site_id),
            id="monitor_host_services",
        )
    )
    return breadcrumb
