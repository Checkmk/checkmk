#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Sequence
from html.parser import HTMLParser
from typing import override
from urllib.parse import parse_qs, urlsplit

import pytest

from cmk.ccc.user import UserId
from cmk.gui import visuals
from cmk.gui.config import Config
from cmk.gui.data_source import data_source_registry
from cmk.gui.exceptions import HTTPRedirect
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.monitor.hosts._legacy_view_link import AllHostsLinkButton, redirect_to_all_hosts
from cmk.gui.type_defs import FilterName, VisualContext
from cmk.gui.views.store import get_all_views
from cmk.web.utils.request_cache import RequestCache

SHORTCUTS = "#page_menu_bar .shortcuts"


class _VueComponentData(HTMLParser):
    """Collects the payload every ``cmk-...`` web component was handed."""

    def __init__(self) -> None:
        super().__init__()
        self.payloads: list[dict[str, object]] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not tag.startswith("cmk-"):
            return
        for name, value in attrs:
            if name == "data" and value is not None:
                self.payloads.append(json.loads(value))


def _button_payload(
    button: AllHostsLinkButton, view_name: str, context: VisualContext | None = None
) -> dict[str, object] | None:
    with html.output_funnel.plugged():
        button(view_name, context or {})
        rendered = html.output_funnel.drain()

    parser = _VueComponentData()
    parser.feed(rendered)
    return parser.payloads[0] if parser.payloads else None


@pytest.mark.usefixtures("request_context")
def test_the_classic_all_hosts_view_offers_the_new_view() -> None:
    payload = _button_payload(AllHostsLinkButton(), "allhosts")

    assert payload is not None
    assert payload["url"] == "monitor_all_hosts.py"


@pytest.mark.usefixtures("request_context")
def test_another_view_is_left_untouched() -> None:
    assert _button_payload(AllHostsLinkButton(), "allservices") is None


@pytest.mark.usefixtures("request_context")
def test_the_button_places_itself_when_no_target_is_configured() -> None:
    payload = _button_payload(AllHostsLinkButton(), "allhosts")

    assert payload is not None
    assert payload["teleport_target"] is None


@pytest.mark.usefixtures("request_context")
def test_the_configured_teleport_target_reaches_the_button() -> None:
    payload = _button_payload(AllHostsLinkButton(SHORTCUTS), "allhosts")

    assert payload is not None
    assert payload["teleport_target"] == SHORTCUTS


@pytest.mark.usefixtures("request_context")
def test_the_new_view_opens_with_the_filters_of_the_classic_one() -> None:
    context: VisualContext = {
        "hostregex": {"host_regex": "web"},
        "wato_folder": {"wato_folder": "linux"},
    }

    payload = _button_payload(AllHostsLinkButton(), "allhosts", context)

    assert payload is not None
    query = parse_qs(urlsplit(str(payload["url"])).query)
    assert {**query, "filter": [json.loads(value) for value in query["filter"]]} == {
        "filter": [{"type": "condition", "field": "name", "op": "contains", "value": "web"}],
        "unapplied": ["wato_folder"],
    }


def _redirect_url(
    view_name: str, context: VisualContext | None = None, dropped: Sequence[FilterName] = ()
) -> str | None:
    try:
        redirect_to_all_hosts(view_name, context or {}, dropped)
    except HTTPRedirect as redirect:
        return redirect.url
    return None


def _view_context(view_name: str, url_vars: dict[str, str]) -> VisualContext:
    """The context the view computes from a link with ``url_vars``."""
    view_spec = get_all_views()[(UserId.builtin(), view_name)]
    for var, value in url_vars.items():
        request.set_var(var, value)
    infos = data_source_registry[view_spec["datasource"]]().infos
    return visuals.active_context_from_request(infos, view_spec["context"], RequestCache(Config()))


@pytest.mark.usefixtures("request_context", "with_user_login")
@pytest.mark.parametrize("view_name", ["allhosts", "searchhost"])
def test_redirect_opens_all_hosts_in_place_of_a_classic_view_of_all_hosts(view_name: str) -> None:
    assert _redirect_url(view_name) == "monitor_all_hosts.py"


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_leaves_another_view_alone() -> None:
    assert _redirect_url("allservices") is None


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_takes_over_the_filters_of_a_host_statistics_part() -> None:
    context = _view_context(
        "searchhost",
        {"hst1": "on", "is_host_scheduled_downtime_depth": "0", "filled_in": "filter"},
    )

    url = _redirect_url("searchhost", context)

    assert url is not None
    query = parse_qs(urlsplit(url).query)
    assert {**query, "filter": [json.loads(value) for value in query["filter"]]} == {
        "filter": [
            {
                "type": "and",
                "children": [
                    {"type": "condition", "field": "state", "op": "one_of", "value": ["DOWN"]},
                    {"type": "condition", "field": "in_downtime", "op": "eq", "value": False},
                ],
            }
        ]
    }


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_names_the_filters_the_link_dropped_apart_from_those_it_could_not_take_over() -> (
    None
):
    url = _redirect_url("allhosts", {"wato_folder": {"wato_folder": "linux"}}, ["opthostgroup"])

    assert url is not None
    query = parse_qs(urlsplit(url).query)
    assert (query["unapplied"], query["dropped"]) == (["wato_folder"], ["opthostgroup"])


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_keeps_the_way_back_to_the_dashboard() -> None:
    request.set_var("_drilled_from", "Main")

    url = _redirect_url("allhosts")

    assert url is not None
    assert parse_qs(urlsplit(url).query)["_drilled_from"] == ["Main"]


@pytest.mark.usefixtures("request_context", "user_without_permissions")
def test_redirect_keeps_the_classic_view_for_a_user_who_may_not_see_all_hosts() -> None:
    assert _redirect_url("searchhost") is None
