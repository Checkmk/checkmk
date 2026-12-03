#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="type-arg"

from collections.abc import Callable, Collection, Mapping, Sequence, Set
from functools import partial
from typing import Literal, NamedTuple, override

import cmk.livestatus_client as livestatus
from cmk.ccc.site import SiteId
from cmk.gui import notifications, sites, visuals
from cmk.gui.config import active_config, Config
from cmk.gui.general_config import MonitoringViews
from cmk.gui.htmllib.generator import HTMLWriter
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _, ungettext
from cmk.gui.logged_in import user
from cmk.gui.monitor.hosts.context_filters import translate_filters_for_link
from cmk.gui.monitor.hosts.page_url import all_hosts_url
from cmk.gui.monitor.legacy_context import ContextFilterTranslation, merge_contexts
from cmk.gui.monitor.services.context_filters import translate_filters_for_all_services_link
from cmk.gui.monitor.services.page_url import all_services_url
from cmk.gui.type_defs import FilterName, VisualContext
from cmk.gui.valuespec import CascadingDropdown, Checkbox, Dictionary, ListOf, TextInput, ValueSpec
from cmk.web.utils.icons import IconNames, StaticIcon
from cmk.web.utils.request_cache import RequestCache
from cmk.web.utils.urls import makeuri_contextless

from ._base import CustomizableSidebarSnapin
from ._helpers import link
from ._registry import CustomSnapinParamsConfig, CustomSnapinParamsRowConfig


class ViewURLParams(NamedTuple):
    total: Sequence[tuple[str, str]]
    handled: Sequence[tuple[str, str]]
    unhandled: Sequence[tuple[str, str | int]]
    stale: Sequence[tuple[str, str]] | None


class OverviewRow(NamedTuple):
    what: str
    title: str
    context: Mapping
    stats: Sequence[int] | None
    views: ViewURLParams


def get_context_url_variables(context: VisualContext) -> list[tuple[str, str]]:
    """Returns the URL variables of a context.
    Returns a list of two-element tuples

    Please note: This does not deal with single contexts.
    """
    add_vars: dict[str, str] = {}
    for filter_vars in context.values():
        add_vars.update(filter_vars)
    return list(add_vars.items())


type Cell = Literal["total", "problems", "unhandled", "stale"]

_HOST_PROBLEMS: VisualContext = {
    "hoststate": {"hst0": "", "hst1": "on", "hst2": "on", "hstp": ""},
    "host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"},
}

# Neither the service nor its host in downtime. Written as each filter a row can set on it, so that
# a row's filter on it is merged by its name. They translate to the same conditions, which a link
# carries once.
_SERVICE_NOT_IN_DOWNTIME: VisualContext = {
    "service_scheduled_downtime_depth": {"is_service_scheduled_downtime_depth": "0"},
    "host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"},
    "in_downtime": {"is_in_downtime": "0"},
}

_SERVICE_PROBLEMS: VisualContext = {
    "svcstate": {"st0": "", "st1": "on", "st2": "on", "st3": "on", "stp": ""},
    **_SERVICE_NOT_IN_DOWNTIME,
    "hoststate": {"hst0": "on", "hst1": "", "hst2": "", "hstp": "on"},
}

# The filters of the objects each count stands for, as the stats queries count them. A link to a
# new monitoring page carries them, together with the filters of the row.
_CELL_CONTEXTS: Mapping[Literal["hosts", "services"], Mapping[Cell, VisualContext]] = {
    "hosts": {
        "total": {},
        "problems": _HOST_PROBLEMS,
        "unhandled": {**_HOST_PROBLEMS, "host_acknowledged": {"is_host_acknowledged": "0"}},
        "stale": {
            "host_staleness": {"is_host_staleness": "1"},
            "host_scheduled_downtime_depth": {"is_host_scheduled_downtime_depth": "0"},
        },
    },
    "services": {
        "total": {},
        "problems": _SERVICE_PROBLEMS,
        "unhandled": {
            **_SERVICE_PROBLEMS,
            "service_acknowledged": {"is_service_acknowledged": "0"},
        },
        "stale": {
            "service_staleness": {"is_service_staleness": "1"},
            **_SERVICE_NOT_IN_DOWNTIME,
            "hoststate": {"hst0": "on", "hst1": "", "hst2": "", "hstp": "on"},
        },
    },
}


def cell_url(
    what: str,
    cell: Cell,
    context: VisualContext,
    classic_view_vars: Sequence[tuple[str, str | int]],
    *,
    default_views: MonitoringViews,
    tag_groups: Set[str],
) -> str:
    """The URL behind a count of a row, filtered by the row's ``context``.

    With the new views as default, the counts of a "hosts" or "services" row link to the new
    "All hosts" or "All services" page, filtered to the objects they count. A filter of the row
    the page cannot apply is named on the page instead of being dropped. Every other count links
    to the classic view of ``classic_view_vars``, and so does a count whose own condition a filter
    of the row contradicts, or the page cannot apply: the new page would show more objects than
    the count, for a reason its banner does not give.
    """
    url: str | None = None
    if default_views == "new":
        match what:
            case "hosts":
                url = _new_page_url(
                    context,
                    _CELL_CONTEXTS["hosts"][cell],
                    lambda merged: translate_filters_for_link(merged, tag_groups=tag_groups),
                    lambda node, unapplied: all_hosts_url(
                        request, filter_node=node, unapplied=unapplied
                    ),
                    tag_groups=tag_groups,
                )
            case "services":
                url = _new_page_url(
                    context,
                    _CELL_CONTEXTS["services"][cell],
                    translate_filters_for_all_services_link,
                    lambda node, unapplied: all_services_url(
                        request, filter_node=node, unapplied=unapplied
                    ),
                    tag_groups=tag_groups,
                )
            case _:
                # No new page shows the objects of other rows, e.g. events.
                pass
    if url is not None:
        return url
    return makeuri_contextless(
        request,
        [*classic_view_vars, *get_context_url_variables(context)],
        filename="view.py",
    )


def _new_page_url[N](
    context: VisualContext,
    cell_context: VisualContext,
    translate: Callable[[VisualContext], ContextFilterTranslation[N]],
    page_url: Callable[[N | None, Sequence[FilterName]], str],
    *,
    tag_groups: Set[str],
) -> str | None:
    """The URL of a new page with the row's filters merged with the count's own, None if a filter
    of the row contradicts the count's own condition, or the page cannot apply it."""
    merged, not_applied = merge_contexts(context, cell_context, tag_groups=tag_groups)
    if not_applied:
        return None
    translation = translate(merged)
    if not cell_context.keys().isdisjoint(translation.unapplied):
        # The page would name the count's own condition instead of applying it.
        return None
    return page_url(translation.filter, translation.unapplied)


def group_by_state(
    acc: dict[str, list[str]],
    id_and_state: tuple[str, str],
) -> dict[str, list[str]]:
    id_, state = id_and_state
    acc[state].append(id_)
    return acc


class TacticalOverviewSnapin(CustomizableSidebarSnapin):
    @staticmethod
    @override
    def type_name() -> str:
        return "tactical_overview"

    @classmethod
    @override
    def title(cls) -> str:
        return _("Overview")

    @classmethod
    @override
    def has_show_more_items(cls) -> bool:
        return True

    @classmethod
    @override
    def description(cls) -> str:
        return _("The total number of hosts and service with and without problems")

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
    def vs_parameters(cls) -> list[tuple[str, ValueSpec]]:
        request_cache = RequestCache(active_config)
        return [
            (
                "rows",
                ListOf(
                    valuespec=Dictionary(
                        elements=[
                            (
                                "title",
                                TextInput(
                                    title=_("Title"),
                                    allow_empty=False,
                                ),
                            ),
                            (
                                "query",
                                CascadingDropdown(
                                    orientation="horizontal",
                                    title=_("Query"),
                                    label=_("Table") + ": ",
                                    choices=[
                                        (
                                            "hosts",
                                            _("Hosts"),
                                            visuals.VisualFilterList(
                                                request_cache=request_cache,
                                                info_list=["host"],
                                            ),
                                        ),
                                        (
                                            "services",
                                            _("Services"),
                                            visuals.VisualFilterList(
                                                request_cache=request_cache,
                                                info_list=["host", "service"],
                                            ),
                                        ),
                                        (
                                            "events",
                                            _("Events"),
                                            visuals.VisualFilterList(
                                                request_cache=request_cache,
                                                info_list=["host", "event"],
                                            ),
                                        ),
                                    ],
                                ),
                            ),
                        ],
                        optional_keys=[],
                    ),
                    title=_("Rows"),
                    add_label=_("Add new row"),
                    del_label=_("Delete this row"),
                    allow_empty=False,
                ),
            ),
            (
                "show_stale",
                Checkbox(
                    title=_("Show stale hosts and services"),
                    default_value=True,
                ),
            ),
            (
                "show_failed_notifications",
                Checkbox(
                    title=_("Show failed notifications"),
                    default_value=True,
                ),
            ),
            (
                "show_sites_not_connected",
                Checkbox(
                    title=_("Display a message if sites are not connected"),
                    default_value=True,
                ),
            ),
        ]

    @classmethod
    @override
    def parameters(cls) -> CustomSnapinParamsConfig:
        return CustomSnapinParamsConfig(
            show_stale=True,
            show_failed_notifications=True,
            show_sites_not_connected=True,
            rows=[
                CustomSnapinParamsRowConfig(query=("hosts", {}), title="Hosts"),
                CustomSnapinParamsRowConfig(query=("services", {}), title="Services"),
                CustomSnapinParamsRowConfig(query=("events", {}), title="Events"),
            ],
        )

    @override
    def show(self, config: Config) -> None:
        self._show_rows(
            config.staleness_threshold,
            config.mkeventd_enabled,
            config.default_monitoring_views,
            tag_groups=frozenset(group.id for group in config.tags.tag_groups),
        )
        self._show_failed_notifications()
        self._show_site_status()

    def _show_rows(
        self,
        staleness_threshold: float,
        mkeventd_enabled: bool,
        default_views: MonitoringViews,
        *,
        tag_groups: Set[str],
    ) -> None:
        rows = self._get_rows(staleness_threshold)

        if bool([r for r in rows if r.stats is None]):
            html.center(_("No data from any site"))
            return

        html.open_table(class_=["tacticaloverview"], cellspacing="2", cellpadding="0", border="0")

        show_stales = self.parameters().show_stale is not None and user.may(
            "general.see_stales_in_tactical_overview"
        )
        has_stale_objects = bool(
            [r for r in rows if r.what != "events" and r.stats is not None and r.stats[-1]]
        )

        for row in rows:
            if row.stats is None:
                continue

            if row.what == "events":
                amount, problems, unhandled_problems = row.stats
                stales = 0

                # no events open and disabled in local site: don't show events
                if amount == 0 and not mkeventd_enabled:
                    continue
            else:
                amount, problems, unhandled_problems, stales = row.stats

            url_of = partial(
                cell_url,
                row.what,
                context=row.context,
                default_views=default_views,
                tag_groups=tag_groups,
            )

            html.open_tr()
            html.th(row.title)
            html.th(_("Problems"), class_="show_more_mode")
            html.th(
                HTMLWriter.render_span(_("Unhandled"), class_="more")
                + HTMLWriter.render_span(_("Unhandled p."), class_="less")
            )
            if show_stales and has_stale_objects:
                html.th(_("Stale"))
            html.close_tr()

            td_class = "col4" if has_stale_objects else "col3"

            html.open_tr()
            url = url_of("total", classic_view_vars=row.views.total)
            html.open_td(class_=["total", td_class])
            html.a("%s" % amount, href=url, title=f"{amount:,}")
            html.close_td()

            cells: list[tuple[int, Cell, Sequence[tuple[str, str | int]]]] = [
                (problems, "problems", row.views.handled),
                (unhandled_problems, "unhandled", row.views.unhandled),
            ]
            for value, ty, classic_view_vars in cells:
                url = url_of(ty, classic_view_vars=classic_view_vars)
                html.open_td(
                    class_=[td_class]
                    + ([] if value == 0 else ["states prob"])
                    + ["show_more_mode" if ty == "problems" else "basic"]
                )
                link(str(value), url, title=f"{value:,}")
                html.close_td()

            if show_stales and has_stale_objects:
                if row.views.stale:
                    url = url_of("stale", classic_view_vars=row.views.stale)
                    html.open_td(class_=[td_class] + ([] if stales == 0 else ["states prob"]))
                    link(str(stales), url, title=f"{stales:,}")
                    html.close_td()
                else:
                    html.td(HTMLWriter.render_span("0"))

            html.close_tr()
        html.close_table()

    def _get_rows(self, staleness_threshold: float) -> list[OverviewRow]:
        rows = []
        for row_config in self.parameters().rows:
            what, context = row_config.query

            if what == "events" and not user.may("mkeventd.see_in_tactical_overview"):
                continue

            stats = self._get_stats(what, context, staleness_threshold)

            rows.append(
                OverviewRow(
                    what=what,
                    title=row_config.title,
                    context=context,
                    stats=stats,
                    views=self._row_views(what),
                )
            )

        return rows

    def _row_views(self, what: Literal["hosts", "services", "events"]) -> ViewURLParams:
        if what == "hosts":
            return ViewURLParams(
                total=[
                    ("view_name", "allhosts"),
                ],
                handled=[
                    ("view_name", "hostproblems"),
                ],
                unhandled=[
                    ("view_name", "hostproblems"),
                    ("is_host_acknowledged", 0),
                ],
                stale=[
                    ("view_name", "stale_hosts"),
                ],
            )

        if what == "services":
            return ViewURLParams(
                total=[
                    ("view_name", "allservices"),
                ],
                handled=[
                    ("view_name", "svcproblems"),
                ],
                unhandled=[
                    ("view_name", "svcproblems"),
                    ("is_service_acknowledged", 0),
                ],
                stale=[
                    ("view_name", "uncheckedsvc"),
                    ("hst0", "on"),
                ],
            )

        if what == "events":
            return ViewURLParams(
                total=[
                    ("view_name", "ec_events"),
                ],
                handled=[
                    ("view_name", "ec_events"),
                    ("event_state_1", "on"),
                    ("event_state_2", "on"),
                    ("event_state_3", "on"),
                ],
                unhandled=[
                    ("view_name", "ec_events"),
                    ("event_phase_open", "on"),
                    ("event_state_1", "on"),
                    ("event_state_2", "on"),
                    ("event_state_3", "on"),
                    ("is_event_host_in_downtime", "0"),
                ],
                stale=None,
            )

        raise NotImplementedError

    def _get_stats(
        self,
        what: Literal["hosts", "services", "events"],
        context: VisualContext,
        staleness_threshold: float,
    ) -> Sequence[int] | None:
        query: str | livestatus.Query
        if what == "hosts":
            context_filters, only_sites = visuals.get_filter_headers(
                infos=["host"], context=context
            )

            query = self._get_host_stats_query(staleness_threshold, context_filters)

        elif what == "services":
            context_filters, only_sites = visuals.get_filter_headers(
                infos=["host", "service"], context=context
            )

            query = self._get_service_stats_query(staleness_threshold, context_filters)

        elif what == "events":
            context_filters, only_sites = visuals.get_filter_headers(
                infos=["host", "event"], context=context
            )

            query = self._get_event_stats_query(context_filters)
        else:
            raise NotImplementedError

        return self._execute_stats_query(
            query,
            auth_domain="ec" if what == "events" else "read",
            only_sites=only_sites,
            deflt=[0, 0, 0] if what == "events" else None,
        )

    def _get_host_stats_query(self, staleness_threshold: float, context_filters: str) -> str:
        return (
            "GET hosts\n"
            # Total
            "Stats: state >= 0\n"
            # Handled problems
            "Stats: state > 0\n"
            "Stats: scheduled_downtime_depth = 0\n"
            "StatsAnd: 2\n"
            # Unhandled problems
            "Stats: state > 0\n"
            "Stats: scheduled_downtime_depth = 0\n"
            "Stats: acknowledged = 0\n"
            "StatsAnd: 3\n"
            # Stale
            "Stats: host_staleness >= %s\n"
            "Stats: host_scheduled_downtime_depth = 0\n"
            "StatsAnd: 2\n"
            "%s"
        ) % (staleness_threshold, context_filters)

    def _get_service_stats_query(self, staleness_threshold: float, context_filters: str) -> str:
        return (
            "GET services\n"
            # Total
            "Stats: state >= 0\n"
            # Handled problems
            "Stats: state > 0\n"
            "Stats: scheduled_downtime_depth = 0\n"
            "Stats: host_scheduled_downtime_depth = 0\n"
            "Stats: host_state = 0\n"
            "StatsAnd: 4\n"
            # Unhandled problems
            "Stats: state > 0\n"
            "Stats: scheduled_downtime_depth = 0\n"
            "Stats: host_scheduled_downtime_depth = 0\n"
            "Stats: acknowledged = 0\n"
            "Stats: host_state = 0\n"
            "StatsAnd: 5\n"
            # Stale
            "Stats: service_staleness >= %s\n"
            "Stats: host_scheduled_downtime_depth = 0\n"
            "Stats: service_scheduled_downtime_depth = 0\n"
            "Stats: host_state = 0\n"
            "StatsAnd: 4\n"
            "%s"
        ) % (staleness_threshold, context_filters)

    def _get_event_stats_query(self, context_filters: str) -> livestatus.Query:
        # In case the user is not allowed to see unrelated events
        ec_filters = ""
        if not user.may("mkeventd.seeall") and not user.may("mkeventd.seeunrelated"):
            ec_filters = "Filter: event_contact_groups != \nFilter: host_name != \nOr: 2\n"

        event_query = (
            # "Events" column
            "GET eventconsoleevents\n"
            "Stats: event_phase = open\n"
            "Stats: event_phase = ack\n"
            "StatsOr: 2\n"
            # "Problems" column
            "Stats: event_phase = open\n"
            "Stats: event_phase = ack\n"
            "StatsOr: 2\n"
            "Stats: event_state != 0\n"
            "StatsAnd: 2\n"
            # "Unhandled" column
            "Stats: event_phase = open\n"
            "Stats: event_state != 0\n"
            "Stats: event_host_in_downtime != 1\n"
            "StatsAnd: 3\n" + ec_filters + context_filters
        )

        # Do not mark the site as dead in case the Event Console is not available.
        return livestatus.Query(
            event_query,
            suppress_exceptions=(
                livestatus.MKLivestatusTableNotFoundError,
                livestatus.MKLivestatusBadGatewayError,
            ),
        )

    def _execute_stats_query(
        self,
        query: str | livestatus.Query,
        auth_domain: str = "read",
        only_sites: list[SiteId] | None = None,
        deflt: Sequence[int] | None = None,
    ) -> Sequence[int] | None:
        try:
            sites.live().set_auth_domain(auth_domain)
            if only_sites:
                sites.live().set_only_sites(only_sites)

            return sites.live().query_summed_stats(query)
        except livestatus.MKLivestatusNotFoundError:
            return deflt
        finally:
            sites.live().set_only_sites(None)
            sites.live().set_auth_domain("read")

    def _show_failed_notifications(self) -> None:
        if self.parameters().show_failed_notifications is None:
            return

        failed_notifications = notifications.number_of_failed_notifications(
            after=notifications.acknowledged_time()
        )
        if not failed_notifications:
            return

        html.open_div(class_="spacertop")
        html.open_div(class_="tacticalalert")

        confirm_url = makeuri_contextless(request, [], filename="clear_failed_notifications.py")
        html.icon_button(
            confirm_url,
            _("Confirm failed notifications"),
            StaticIcon(IconNames.delete),
        )

        view_url = makeuri_contextless(
            request,
            [("view_name", "failed_notifications")],
            filename="view.py",
        )

        html.a(
            _("%(failed_notifications)d failed notifications")
            % {"failed_notifications": failed_notifications},
            href=view_url,
        )
        html.close_div()
        html.close_div()

    def _show_site_status(self) -> None:
        if self.parameters().show_sites_not_connected is None:
            return

        site_states = sites.get_grouped_site_states()

        disabled = site_states["disabled"]
        if disabled.site_ids:
            self._create_status_box(disabled.site_ids, "tacticalinfo", disabled.readable)

        error = site_states["error"]
        if error.site_ids:
            self._create_status_box(error.site_ids, "tacticalalert", error.readable)

    def _create_status_box(
        self,
        site_ids: Collection[SiteId],
        css_class: str,
        site_status: str,
    ) -> None:
        html.open_div(class_="spacertop")
        html.open_div(class_=css_class)
        message_template = ungettext(
            "%(count)d site is %(site_status)s.",
            "%(count)d sites are %(site_status)s.",
            len(site_ids),
        )
        message = message_template % {"count": len(site_ids), "site_status": site_status}
        tooltip_template = ungettext(
            "Associated hosts, services and events are not included "
            "in the Tactical Overview. The %(site_status)s site is %(site_ids)s.",
            "Associated hosts, services and events are not included "
            "in the Tactical Overview. The %(site_status)s sites are %(site_ids)s.",
            len(site_ids),
        )
        tooltip = tooltip_template % {
            "site_status": site_status,
            "site_ids": ", ".join(site_ids),
        }

        if user.may("wato.sites"):
            url = makeuri_contextless(request, [("mode", "sites")], filename="wato.py")
            html.icon_button(url, tooltip, StaticIcon(IconNames.sites))
            html.a(message, href=url)
        else:
            html.static_icon(StaticIcon(IconNames.sites), title=tooltip)
            html.write_text_permissive(message)
        html.close_div()
        html.close_div()
