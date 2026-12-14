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
from cmk.gui.monitor.services._legacy_view_link import (
    AllServicesLinkButton,
    HostServicesLinkButton,
    redirect_to_new_services_view,
)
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
    button: AllServicesLinkButton | HostServicesLinkButton,
    view_name: str,
    context: VisualContext | None = None,
) -> dict[str, object] | None:
    with html.output_funnel.plugged():
        button(view_name, context or {})
        rendered = html.output_funnel.drain()

    parser = _VueComponentData()
    parser.feed(rendered)
    return parser.payloads[0] if parser.payloads else None


@pytest.fixture(name="host_in_request")
def fixture_host_in_request() -> None:
    request.set_var("host", "heute")
    request.set_var("site", "heute")


@pytest.mark.usefixtures("request_context", "host_in_request")
def test_the_classic_services_view_offers_the_new_view() -> None:
    payload = _button_payload(HostServicesLinkButton(), "host")

    assert payload is not None
    assert payload["url"] == "monitor_host_services.py?host=heute&site=heute"


@pytest.mark.usefixtures("request_context", "host_in_request")
def test_another_view_is_left_untouched() -> None:
    assert _button_payload(HostServicesLinkButton(), "allhosts") is None


@pytest.mark.usefixtures("request_context")
def test_a_view_without_a_host_is_left_untouched() -> None:
    request.set_var("site", "heute")

    assert _button_payload(HostServicesLinkButton(), "host") is None


@pytest.mark.usefixtures("request_context")
def test_a_view_without_a_site_is_left_untouched() -> None:
    request.set_var("host", "heute")

    assert _button_payload(HostServicesLinkButton(), "host") is None


@pytest.mark.usefixtures("request_context", "host_in_request")
def test_the_button_places_itself_when_no_target_is_configured() -> None:
    payload = _button_payload(HostServicesLinkButton(), "host")

    assert payload is not None
    assert payload["teleport_target"] is None


@pytest.mark.usefixtures("request_context", "host_in_request")
def test_the_configured_teleport_target_reaches_the_button() -> None:
    payload = _button_payload(HostServicesLinkButton(SHORTCUTS), "host")

    assert payload is not None
    assert payload["teleport_target"] == SHORTCUTS


@pytest.mark.usefixtures("request_context", "host_in_request")
def test_the_new_view_opens_with_the_filters_of_the_classic_one() -> None:
    context: VisualContext = {
        "host": {"host": "heute"},
        "serviceregex": {"service_regex": "CPU"},
        "hoststate": {"hst0": "", "hst1": "on", "hst2": "on", "hstp": ""},
    }

    payload = _button_payload(HostServicesLinkButton(), "host", context)

    assert payload is not None
    query = parse_qs(urlsplit(str(payload["url"])).query)
    assert {**query, "filter": [json.loads(value) for value in query["filter"]]} == {
        "host": ["heute"],
        "site": ["heute"],
        "filter": [{"type": "condition", "field": "name", "op": "contains", "value": "CPU"}],
        "unapplied": ["hoststate"],
    }


@pytest.mark.usefixtures("request_context")
def test_the_classic_all_services_view_offers_the_new_view_and_a_survey() -> None:
    payload = _button_payload(AllServicesLinkButton(), "allservices")

    assert payload is not None
    assert payload["url"] == "monitor_all_services.py"
    assert payload["survey_url"] == "https://survey.checkmk.com/index.php/527348?lang=en"


@pytest.mark.usefixtures("request_context")
def test_all_services_button_leaves_other_views_untouched() -> None:
    assert _button_payload(AllServicesLinkButton(), "host") is None


@pytest.mark.usefixtures("request_context")
def test_the_new_all_services_view_opens_with_the_filters_of_the_classic_one() -> None:
    context: VisualContext = {
        "serviceregex": {"service_regex": "CPU"},
        "hostalias": {"hostalias": "web"},
    }

    payload = _button_payload(AllServicesLinkButton(), "allservices", context)

    assert payload is not None
    parts = urlsplit(str(payload["url"]))
    query = parse_qs(parts.query)
    assert (
        parts.path,
        {**query, "filter": [json.loads(value) for value in query["filter"]]},
    ) == (
        "monitor_all_services.py",
        {
            "filter": [{"type": "condition", "field": "name", "op": "contains", "value": "CPU"}],
            "unapplied": ["hostalias"],
        },
    )


def _redirect_url(
    view_name: str, context: VisualContext | None = None, dropped: Sequence[FilterName] = ()
) -> str | None:
    try:
        redirect_to_new_services_view(view_name, context or {}, dropped)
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
@pytest.mark.parametrize("view_name", ["allservices", "searchsvc"])
def test_redirect_opens_all_services_in_place_of_a_classic_view_of_all_services(
    view_name: str,
) -> None:
    assert _redirect_url(view_name) == "monitor_all_services.py"


@pytest.mark.usefixtures("request_context", "with_user_login", "host_in_request")
def test_redirect_opens_services_of_host_in_place_of_the_classic_one() -> None:
    assert _redirect_url("host") == "monitor_host_services.py?host=heute&site=heute"


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_keeps_the_classic_services_of_a_host_without_a_site() -> None:
    request.set_var("host", "heute")

    assert _redirect_url("host") is None


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_leaves_another_view_alone() -> None:
    assert _redirect_url("allhosts") is None


@pytest.mark.usefixtures("request_context", "with_user_login")
def test_redirect_takes_over_the_filters_of_a_service_statistics_part() -> None:
    context = _view_context(
        "searchsvc",
        {"hst0": "on", "st2": "on", "is_in_downtime": "0", "filled_in": "filter"},
    )

    url = _redirect_url("searchsvc", context)

    assert url is not None
    query = parse_qs(urlsplit(url).query)
    assert {**query, "filter": [json.loads(value) for value in query["filter"]]} == {
        "filter": [
            {
                "type": "and",
                "children": [
                    {"type": "condition", "field": "state", "op": "one_of", "value": ["CRIT"]},
                    {"type": "condition", "field": "in_downtime", "op": "eq", "value": False},
                    {"type": "condition", "field": "host_in_downtime", "op": "eq", "value": False},
                    {"type": "condition", "field": "host_state", "op": "one_of", "value": ["UP"]},
                ],
            }
        ],
    }


@pytest.mark.usefixtures("request_context", "with_user_login", "host_in_request")
def test_redirect_names_the_filters_the_link_dropped_apart_from_those_it_could_not_take_over() -> (
    None
):
    url = _redirect_url("host", {"hoststate": {"hst1": "on"}}, ["host_labels"])

    assert url is not None
    query = parse_qs(urlsplit(url).query)
    assert (query["unapplied"], query["dropped"]) == (["hoststate"], ["host_labels"])


@pytest.mark.usefixtures("request_context", "with_user_login", "host_in_request")
@pytest.mark.parametrize("view_name", ["allservices", "host"])
def test_redirect_keeps_the_way_back_to_the_dashboard(view_name: str) -> None:
    request.set_var("_drilled_from", "Main")

    url = _redirect_url(view_name)

    assert url is not None
    assert parse_qs(urlsplit(url).query)["_drilled_from"] == ["Main"]


@pytest.mark.usefixtures("request_context", "user_without_permissions")
def test_redirect_keeps_the_classic_view_for_a_user_who_may_not_see_all_services() -> None:
    assert _redirect_url("searchsvc") is None
