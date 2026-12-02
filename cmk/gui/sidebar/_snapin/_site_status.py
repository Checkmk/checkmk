#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from typing import override

from cmk.ccc.site import SiteId
from cmk.gui import sites, user_sites
from cmk.gui.config import Config
from cmk.gui.htmllib.generator import ClickAction
from cmk.gui.htmllib.html import html
from cmk.gui.http import request, response
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.pages import PageContext
from cmk.gui.type_defs import RoleName
from cmk.gui.utils.session import session
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.html import HTML
from cmk.web.utils.urls import makeuri_contextless

from ._base import PageHandlers, SidebarSnapin
from ._cache import SnapinCache
from ._helpers import begin_footnote_links, end_footnote_links, link, render_link


class SiteStatus(SidebarSnapin):
    @staticmethod
    @override
    def type_name() -> str:
        return "sitestatus"

    @classmethod
    @override
    def refresh_regularly(cls) -> bool:
        return True

    @classmethod
    @override
    def cache_rendered_content(cls) -> bool:
        return True

    @classmethod
    @override
    def title(cls) -> str:
        return _("Site status")

    @classmethod
    @override
    def description(cls) -> str:
        return _(
            "Connection state of each site and button for enabling "
            "and disabling the site connection"
        )

    @override
    def show(self, config: Config) -> None:
        html.open_table(cellspacing="0", class_="sitestate")

        sites.update_site_states_from_dead_sites()

        for sitename, _sitealias in user_sites.sorted_sites(config.sites, user):
            site = config.sites[sitename]

            state = sites.states().get(sitename, sites.SiteStatus({})).get("state")

            if state is None:
                state = "missing"
                switch = "missing"
                text = HTML.with_escaping(sitename)

            elif state == "disabled":
                switch = "on"
                text = HTML.with_escaping(site["alias"])
            else:
                switch = "off"
                text = render_link(site["alias"], "view.py?view_name=sitehosts&site=%s" % sitename)

            html.open_tr()
            html.td(text, class_="left")
            html.open_td(class_="state")
            if switch == "missing":
                html.status_label(content=state, status=state, title=_("Site is missing"))
            else:
                url = makeuri_contextless(
                    request,
                    [
                        ("_site_switch", f"{sitename}:{switch}"),
                    ],
                    filename="switch_site.py",
                )
                html.status_label_button(
                    content=state,
                    status=state,
                    title=_("Enable this site") if state == "disabled" else _("Disable this site"),
                    click_action=ClickAction(action="switch_site", arguments={"url": url}),
                )
            html.close_tr()
        html.close_table()

        enable_all_url = makeuri_contextless(
            request,
            [
                ("_new_state", "online"),
            ],
            filename="set_all_sites.py",
        )
        disable_all_url = makeuri_contextless(
            request,
            [
                ("_new_state", "disabled"),
            ],
            filename="set_all_sites.py",
        )

        begin_footnote_links()
        link(
            _("Enable all"),
            "#",
            click_action=ClickAction(action="switch_site", arguments={"url": enable_all_url}),
        )
        link(
            _("Disable all"),
            "#",
            click_action=ClickAction(action="switch_site", arguments={"url": disable_all_url}),
        )
        end_footnote_links()

    @classmethod
    @override
    def allowed_roles(cls) -> list[RoleName]:
        return ["user", "admin"]

    @override
    def page_handlers(self) -> PageHandlers:
        return {
            "switch_site": self._ajax_switch_site,
            "set_all_sites": self._ajax_set_all_sites,
        }

    def _ajax_switch_site(self, ctx: PageContext) -> None:
        check_csrf_token(session, request, i18n=_)
        response.set_content_type("application/json")
        # _site_switch=sitename1:on,sitename2:off,...
        if not user.may("sidesnap.sitestatus"):
            return

        switch_var = request.var("_site_switch")
        if switch_var:
            for info in switch_var.split(","):
                sitename_str, onoff = info.split(":")
                sitename = SiteId(sitename_str)
                if sitename not in ctx.config.sites:
                    continue

                if onoff == "on":
                    user.enable_site(sitename)
                else:
                    user.disable_site(sitename)

            user.save_site_config()
            SnapinCache.for_logged_in_user(ctx.config).invalidate_user()

    def _ajax_set_all_sites(self, ctx: PageContext) -> None:
        sites.update_site_states_from_dead_sites()
        new_state = request.var("_new_state")

        for sitename, _sitealias in user_sites.sorted_sites(ctx.config.sites, user):
            current_state = sites.states().get(sitename, sites.SiteStatus({})).get("state")

            # Enable all disabled sites
            if new_state == "online" and current_state == "disabled":
                user.enable_site(SiteId(sitename))
            # Disable all online sites
            elif new_state == "disabled" and current_state == "online":
                user.disable_site(SiteId(sitename))

        user.save_site_config()
        SnapinCache.for_logged_in_user(ctx.config).invalidate_user()
