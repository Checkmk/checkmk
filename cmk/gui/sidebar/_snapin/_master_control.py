#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import json
from contextlib import AbstractContextManager as ContextManager
from contextlib import nullcontext
from typing import override

from cmk.ccc.site import SiteId
from cmk.gui import site_config, sites, user_sites
from cmk.gui.config import Config
from cmk.gui.htmllib.foldable_container import foldable_container
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.htmllib.html import html
from cmk.gui.http import request, response
from cmk.gui.i18n import _
from cmk.gui.log import logger
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.utils.session import session
from cmk.gui.watolib.audit_log import log_audit
from cmk.livestatus_client import (
    DisableEventHandlers,
    DisableFlapDetection,
    DisableNotifications,
    DisablePerformanceData,
    EnableEventHandlers,
    EnableFlapDetection,
    EnableNotifications,
    EnablePerformanceData,
    LivestatusClient,
    StartExecutingHostChecks,
    StartExecutingServiceChecks,
    StopExecutingHostChecks,
    StopExecutingServiceChecks,
)
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.urls import makeuri_contextless

from ._base import PageHandlers, SidebarSnapin
from ._cache import SnapinCache
from ._helpers import write_snapin_exception


class MasterControlSnapin(SidebarSnapin):
    @staticmethod
    @override
    def type_name() -> str:
        return "master_control"

    @classmethod
    @override
    def title(cls) -> str:
        return _("Master control")

    @classmethod
    @override
    def description(cls) -> str:
        return _("Buttons for globally switching states such as enabling checks and notifications")

    @override
    def show(self, config: Config) -> None:
        items = self._core_toggles()
        sites.update_site_states_from_dead_sites()

        site_status_info: dict[SiteId, list] = {}
        try:
            sites.live().set_prepend_site(True)
            for row in sites.live().query(
                "GET status\nColumns: %s" % " ".join([i[0] for i in items])
            ):
                site_id, values = row[0], row[1:]
                site_status_info[site_id] = values
        finally:
            sites.live().set_prepend_site(False)

        for site_id, site_alias in user_sites.sorted_sites(config.sites, user):
            container: ContextManager[bool] = (
                foldable_container(
                    treename="master_control",
                    id_=site_id,
                    isopen=user.get_tree_state("master_control", site_id, True),
                    title=site_alias,
                )
                if not site_config.is_single_local_site(config.sites)
                else nullcontext(False)
            )
            with container:
                try:
                    self._show_master_control_site(site_id, site_status_info, items)
                except Exception as e:
                    logger.exception(
                        "error rendering master control for site %(site_id)s", {"site_id": site_id}
                    )
                    write_snapin_exception(e)
                    self.mark_rendered_incompletely()

    @classmethod
    @override
    def refresh_regularly(cls) -> bool:
        return True

    @classmethod
    @override
    def cache_rendered_content(cls) -> bool:
        return True

    @override
    def cache_variant(self) -> str:
        return json.dumps(user.get_tree_states("master_control"), sort_keys=True)

    def _core_toggles(self) -> list[tuple[str, str]]:
        return [
            ("enable_notifications", _("Notifications")),
            ("execute_service_checks", _("Service checks")),
            ("execute_host_checks", _("Host checks")),
            ("enable_flap_detection", _("Flap detection")),
            ("enable_event_handlers", _("Event handlers")),
            ("process_performance_data", _("Metrics")),
            ("enable_event_handlers", _("Alert handlers")),
        ]

    def _show_master_control_site(
        self,
        site_id: SiteId,
        site_status_info: dict[SiteId, list],
        items: list[tuple[str, str]],
    ) -> None:
        site_state = sites.states().get(site_id)

        if not site_state:
            html.show_error(_("Site state is unknown"))
            return

        if site_state["state"] == "dead":
            if site_state.get("exception"):
                html.show_error(str(site_state["exception"]))
            else:
                html.show_error(_("Site is dead"))
            return

        if site_state["state"] == "disabled":
            html.show_message(_("Site is disabled"))
            return

        if site_state["state"] == "unknown":
            if site_state.get("exception"):
                html.show_error(str(site_state["exception"]))
            else:
                html.show_error(_("Site state is unknown"))
            return

        # Like the status columns, the core is known only for a site that is online.
        if site_state["state"] != "online":
            html.show_error(sites.site_state_titles()[site_state["state"]])
            return

        is_cmc = site_state["core"] == "cmc"

        try:
            site_info = site_status_info[site_id]
        except KeyError:
            html.show_error(_("Site state is unknown"))
            return

        html.open_table(class_="master_control")
        for i, (colname, title) in enumerate(items):
            # Do not show event handlers on Checkmk Micro Core
            if is_cmc and title == _("Event handlers"):
                continue

            if not is_cmc and title == _("Alert handlers"):
                continue

            colvalue = site_info[i]
            url = makeuri_contextless(
                request,
                [
                    ("site", site_id),
                    ("switch", colname),
                    ("state", "%d" % (1 - colvalue)),
                ],
                filename="switch_master_state.py",
            )

            html.open_tr()
            html.td(title, class_="left")
            html.open_td()
            html.toggle_switch(
                enabled=colvalue,
                help_txt=_("Switch '%(title)s' to '%(state)s'")
                % {"title": title, "state": _("off") if colvalue else _("on")},
                click_action=ClickAction(action="switch_master_state", arguments={"url": url}),
                class_=["large"],
            )
            html.close_td()
            html.close_tr()

        html.close_table()

    @classmethod
    @override
    def allowed_roles(cls) -> list[str]:
        return ["admin"]

    @override
    def page_handlers(self) -> PageHandlers:
        return {
            "switch_master_state": self._ajax_switch_masterstate,
        }

    def _ajax_switch_masterstate(self, ctx: PageContext) -> None:
        check_csrf_token(session, request, i18n=_)
        response.set_content_type("text/plain")

        if not user.may("sidesnap.master_control"):
            return

        site = SiteId(request.get_ascii_input_mandatory("site"))
        column = request.get_ascii_input_mandatory("switch")
        state = request.get_integer_input_mandatory("state")
        commands = {
            ("enable_notifications", 1): EnableNotifications(),
            ("enable_notifications", 0): DisableNotifications(),
            ("execute_service_checks", 1): StartExecutingServiceChecks(),
            ("execute_service_checks", 0): StopExecutingServiceChecks(),
            ("execute_host_checks", 1): StartExecutingHostChecks(),
            ("execute_host_checks", 0): StopExecutingHostChecks(),
            ("enable_flap_detection", 1): EnableFlapDetection(),
            ("enable_flap_detection", 0): DisableFlapDetection(),
            ("process_performance_data", 1): EnablePerformanceData(),
            ("process_performance_data", 0): DisablePerformanceData(),
            ("enable_event_handlers", 1): EnableEventHandlers(),
            ("enable_event_handlers", 0): DisableEventHandlers(),
        }

        command = commands.get((column, state))
        if not command:
            html.write_text_permissive(
                _("Command %(column)s/%(state)d not found") % {"column": column, "state": state}
            )
            return
        LivestatusClient(sites.live()).command(command, site)
        sites.live().set_only_sites([site])
        sites.live().query(
            "GET status\nWaitTrigger: program\nWaitTimeout: 10000\nWaitCondition: %s = %d\nColumns: %s\n"
            % (column, state, column)
        )
        sites.live().set_only_sites()
        SnapinCache.for_logged_in_user(ctx.config).invalidate_snapin(self.type_name())

        log_audit(
            action="master-control-toggle",
            message=_("Set '%(title)s' to '%(state)s' on site %(site)s")
            % {
                "title": dict(self._core_toggles())[column],
                "state": _("on") if state == 1 else _("off"),
                "site": site,
            },
            user_id=user.id,
            use_git=False,
        )

        self.show(ctx.config)
