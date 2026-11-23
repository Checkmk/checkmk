#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import override

import pytest

from cmk.bi.aggregation import BIAggregation
from cmk.bi.lib import SitesCallback
from cmk.bi.node_generator import BINodeGenerator
from cmk.bi.rule import BIRule
from cmk.bi.rule_interface import bi_rule_id_registry
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import SiteId
from cmk.gui.bi._config import (
    AjaxBIAggregationPreview,
    AjaxBIRulePreview,
    BIModeEditAggregation,
    ModeBIEditRule,
)
from cmk.gui.bi._preview import aggregation_preview, rule_preview
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import request
from cmk.gui.pages import AjaxPage, PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.valuespec import ValueSpec
from cmk.livestatus_client import LivestatusResponse, LivestatusRow, Query

_SITE = SiteId("heute")
_RULE_ID = "preview_rule"
_MAIN_FOLDER = ("", "Main")
_XFAIL_DISCLOSURE = pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="BI preview searches objects the user is not a contact for",
)


@dataclass(frozen=True)
class _Host:
    name: str
    is_contact: bool
    services: Mapping[str, bool] = field(default_factory=dict)
    """Service description -> whether livestatus authorizes the user for the service"""
    children: Sequence[str] = ()


@dataclass(frozen=True)
class _FakeMonitoring:
    """Livestatus as BI queries it

    The fetch of the full structure data is unfiltered. Every other query
    runs with the user's BI authorization: it only returns what the user is
    a contact for, unless the user may see all objects in BI.
    """

    hosts: Sequence[_Host]
    user_sees_all: bool = False

    def sites_callback(self) -> SitesCallback:
        return SitesCallback(
            all_sites_with_id_and_online=lambda: [(_SITE, True)],
            query=self.query,
            translate=lambda s: s,
        )

    def query(
        self,
        query: Query,
        only_sites: list[SiteId] | None = None,  # noqa: ARG002
        fetch_full_data: bool = False,
    ) -> LivestatusResponse:
        table, columns = _table_and_columns(query)
        tables: Mapping[str, Sequence[Mapping[str, object]]] = {
            "status": [{"program_start": 1}],
            "hosts": [
                self._host_row(host, fetch_full_data)
                for host in self.hosts
                if self._visible(host.is_contact, fetch_full_data)
            ],
            "services": [
                {"host_name": host.name, "description": description, "tags": {}, "labels": {}}
                for host in self.hosts
                for description, is_contact in host.services.items()
                if self._visible(is_contact, fetch_full_data)
            ],
        }
        return LivestatusResponse(
            [LivestatusRow([_SITE, *(row[column] for column in columns)]) for row in tables[table]]
        )

    def _visible(self, is_contact: bool, fetch_full_data: bool) -> bool:
        return fetch_full_data or self.user_sees_all or is_contact

    def _host_row(self, host: _Host, fetch_full_data: bool) -> Mapping[str, object]:
        return {
            "host_name": host.name,
            "host_services": [
                description
                for description, is_contact in host.services.items()
                if self._visible(is_contact, fetch_full_data)
            ],
            "host_tags": {},
            "host_labels": {},
            "host_childs": list(host.children),
            "host_parents": [other.name for other in self.hosts if host.name in other.children],
            "host_alias": f"{host.name} alias",
            "host_filename": "/wato/hosts.mk",
        }


def _table_and_columns(query: Query) -> tuple[str, list[str]]:
    lines = str(query).splitlines()
    table = lines[0].removeprefix("GET ")
    columns = next(line for line in lines if line.startswith("Columns: ")).removeprefix("Columns: ")
    if table == "hosts":
        # Livestatus accepts host columns with and without the "host_" prefix
        return table, [c if c.startswith("host_") else f"host_{c}" for c in columns.split()]
    return table, columns.split()


def _host_search(refer_to: str) -> dict[str, object]:
    return {
        "type": "host_search",
        "conditions": {
            "host_folder": "",
            "host_label_groups": [],
            "host_tags": {},
            "host_choice": {"type": "all_hosts"},
        },
        "refer_to": {"type": refer_to},
    }


def _service_search(service_regex: str) -> dict[str, object]:
    return {
        "type": "service_search",
        "conditions": {
            "host_folder": "",
            "host_label_groups": [],
            "host_tags": {},
            "host_choice": {"type": "all_hosts"},
            "service_regex": service_regex,
            "service_label_groups": [],
        },
    }


def _rule(search: Mapping[str, object], arguments: Sequence[str] = ()) -> BIRule:
    node = BINodeGenerator.schema()().dump({})
    node["search"] = search
    config = BIRule.schema()().dump({"id": _RULE_ID})
    config["nodes"] = [node]
    config["params"] = {"arguments": list(arguments)}
    return BIRule(config)


def _aggregation(search: Mapping[str, object]) -> BIAggregation:
    config = BIAggregation.schema()().dump({"id": "preview_aggregation"})
    config["node"]["search"] = search
    return BIAggregation(config)


class _FormInputs(HTMLParser):
    """The values a browser posts for the inputs of a rendered form"""

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}
        self._select: str | None = None

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        name = attributes.get("name")
        if tag == "input" and name:
            if attributes.get("type") in ("checkbox", "radio") and "checked" not in attributes:
                return
            # The browser numbers the rows of ListOf valuespecs on page load
            row = re.fullmatch(r".*(?<!_orig)_indexof_(\d+)", name)
            self.values[name] = row.group(1) if row else attributes.get("value") or ""
        elif tag == "select":
            self._select = name
        elif (
            tag == "option"
            and self._select is not None
            and ("selected" in attributes or self._select not in self.values)
        ):
            self.values[self._select] = attributes.get("value") or ""


def _submit_form[T](valuespec: ValueSpec[T], varprefix: str, value: T) -> None:
    """Set the request vars the browser posts for the editor form showing the value

    Rendering the form keeps the vars in sync with the valuespec, unlike
    setting them by hand.
    """
    with output_funnel.plugged():
        valuespec.render_input(varprefix, value)
        form = output_funnel.drain()
    inputs = _FormInputs()
    inputs.feed(form)
    for name, input_value in inputs.values.items():
        request.set_var(name, input_value)
    request.set_var("varprefix", varprefix)


def _submit_rule_form() -> None:
    # The editor renders what the schema loads, see ModeBIEditRule.page
    schema = BIRule.schema()()
    _submit_form(
        ModeBIEditRule.valuespec(lambda: [_MAIN_FOLDER], rule_id=None),
        "rule",
        schema.load(schema.dump(_rule(_host_search("host")))),
    )
    request.set_var("example_arguments", "[]")


def _submit_aggregation_form() -> None:
    # The editor renders what the schema loads, see BIModeEditAggregation.page
    schema = BIAggregation.schema()()
    _submit_form(
        BIModeEditAggregation.get_vs_aggregation(lambda: [_MAIN_FOLDER], aggregation_id=None),
        "aggr",
        schema.load(schema.dump(_aggregation(_host_search("host")))),
    )


_PREVIEW_PAGES = [
    pytest.param(AjaxBIRulePreview, _submit_rule_form, id="rule"),
    pytest.param(AjaxBIAggregationPreview, _submit_aggregation_form, id="aggregation"),
]


@pytest.fixture(name="rule_registry")
def fixture_rule_registry() -> Iterator[None]:
    yield
    # Loading the BI packs for the preview may already have reset the registry
    if _RULE_ID in bi_rule_id_registry:
        bi_rule_id_registry.unregister(_RULE_ID)


@pytest.fixture(name="ctx")
def fixture_ctx(request_context: None, load_config: Config) -> PageContext:  # noqa: ARG001
    return PageContext(
        config=load_config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(load_config, all_permissions()),
    )


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_sets_rule_arguments_to_the_examples_given(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True)])

    preview = rule_preview(
        _rule(_host_search("host"), arguments=["FIRST", "SECOND"]),
        ["first example"],
        monitoring.sites_callback(),
        tmp_path / "bi.mk",
    )

    assert [(row.get("$FIRST$"), row.get("$SECOND$")) for row in preview[0]] == [
        ("first example", None)
    ]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_no_matches(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = rule_preview(
        _rule(_host_search("host")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"No matches": ""}]]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_one_match_without_arguments(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = rule_preview(
        _rule({"type": "empty"}), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"One match without arguments": ""}]]


@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_reports_search_errors(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True, services={"CPU": True})])

    preview = rule_preview(
        _rule(_service_search("(")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert [list(row) for row in preview[0]] == [["Error"]]


@pytest.mark.usefixtures("allow_redis", "request_context")
def test_aggregation_preview_reports_no_matches(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[])

    preview = aggregation_preview(
        _aggregation(_host_search("host")), monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert preview == [[{"No matches": ""}]]


@pytest.mark.usefixtures("allow_redis", "request_context")
def test_aggregation_preview_reports_search_errors(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("host", is_contact=True, services={"CPU": True})])

    preview = aggregation_preview(
        _aggregation(_service_search("(")), monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert [list(row) for row in preview[0]] == [["Error"]]


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_lists_only_hosts_the_user_is_a_contact_for(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[_Host("visible", is_contact=True), _Host("hidden", is_contact=False)]
    )

    preview = rule_preview(
        _rule(_host_search("host")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$HOSTNAME$"] for row in preview[0]} == {"visible"}


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_lists_only_services_the_user_may_see(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[
            _Host(
                "visible",
                is_contact=True,
                services={"Visible service": True, "Hidden service": False},
            ),
        ]
    )

    preview = rule_preview(
        _rule(_service_search("(.*)")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$2$"] for row in preview[0]} == {"Visible service"}


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_lists_no_services_of_hosts_the_user_may_not_see(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[
            _Host("visible", is_contact=True, services={"Visible service": True}),
            _Host("hidden", is_contact=False, services={"Service of hidden host": True}),
        ]
    )

    preview = rule_preview(
        _rule(_service_search("(.*)")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$2$"] for row in preview[0]} == {"Visible service"}


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_lists_only_children_the_user_is_a_contact_for(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[
            _Host("parent", is_contact=True, children=["visible child", "hidden child"]),
            _Host("visible child", is_contact=True),
            _Host("hidden child", is_contact=False),
        ]
    )

    preview = rule_preview(
        _rule(_host_search("child")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$HOSTNAME$"] for row in preview[0]} == {"visible child"}


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("rule_registry", "allow_redis", "request_context")
def test_rule_preview_lists_only_parents_the_user_is_a_contact_for(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[
            _Host("visible parent", is_contact=True, children=["child"]),
            _Host("hidden parent", is_contact=False, children=["child"]),
            _Host("child", is_contact=True),
        ]
    )

    preview = rule_preview(
        _rule(_host_search("parent")), [], monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$2$"] for row in preview[0]} == {"visible parent"}


@_XFAIL_DISCLOSURE
@pytest.mark.usefixtures("allow_redis", "request_context")
def test_aggregation_preview_lists_only_hosts_the_user_is_a_contact_for(tmp_path: Path) -> None:
    monitoring = _FakeMonitoring(
        hosts=[_Host("visible", is_contact=True), _Host("hidden", is_contact=False)]
    )

    preview = aggregation_preview(
        _aggregation(_host_search("host")), monitoring.sites_callback(), tmp_path / "bi.mk"
    )

    assert {row["$HOSTNAME$"] for row in preview[0]} == {"visible"}


@pytest.mark.parametrize("page_type, submit_form", _PREVIEW_PAGES)
@pytest.mark.usefixtures("rule_registry", "allow_redis", "patch_theme", "with_user_login")
def test_preview_page_lists_search_results_for_user_with_bi_permissions(
    page_type: Callable[[Callable[[], SitesCallback]], AjaxPage],
    submit_form: Callable[[], None],
    ctx: PageContext,
) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("visible", is_contact=True)])
    submit_form()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    result = page_type(monitoring.sites_callback).page(ctx)

    assert isinstance(result, dict)
    assert {row["$HOSTNAME$"] for row in result["data"][0]} == {"visible"}


@pytest.mark.xfail(
    strict=True, raises=pytest.fail.Exception, reason="BI preview pages check no permission"
)
@pytest.mark.parametrize("page_type, submit_form", _PREVIEW_PAGES)
@pytest.mark.usefixtures("rule_registry", "allow_redis", "patch_theme", "user_without_permissions")
def test_preview_page_rejects_user_without_bi_permissions(
    page_type: Callable[[Callable[[], SitesCallback]], AjaxPage],
    submit_form: Callable[[], None],
    ctx: PageContext,
) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("visible", is_contact=True)])
    submit_form()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    with pytest.raises(MKAuthException):
        page_type(monitoring.sites_callback).page(ctx)


@pytest.mark.xfail(
    strict=True, raises=pytest.fail.Exception, reason="BI preview pages check no CSRF token"
)
@pytest.mark.parametrize("page_type, submit_form", _PREVIEW_PAGES)
@pytest.mark.usefixtures("rule_registry", "allow_redis", "patch_theme", "with_user_login")
def test_preview_page_rejects_request_without_csrf_token(
    page_type: Callable[[Callable[[], SitesCallback]], AjaxPage],
    submit_form: Callable[[], None],
    ctx: PageContext,
) -> None:
    monitoring = _FakeMonitoring(hosts=[_Host("visible", is_contact=True)])
    submit_form()

    with pytest.raises(MKGeneralException, match="No CSRF token received"):
        page_type(monitoring.sites_callback).page(ctx)


@_XFAIL_DISCLOSURE
@pytest.mark.parametrize("page_type, submit_form", _PREVIEW_PAGES)
@pytest.mark.usefixtures("rule_registry", "allow_redis", "patch_theme", "with_user_login")
def test_preview_page_lists_only_hosts_the_user_is_a_contact_for(
    page_type: Callable[[Callable[[], SitesCallback]], AjaxPage],
    submit_form: Callable[[], None],
    ctx: PageContext,
) -> None:
    monitoring = _FakeMonitoring(
        hosts=[_Host("visible host", is_contact=True), _Host("hidden host", is_contact=False)]
    )
    submit_form()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    result = page_type(monitoring.sites_callback).page(ctx)

    assert isinstance(result, dict)
    assert {row["$HOSTNAME$"] for row in result["data"][0]} == {"visible host"}


@pytest.mark.parametrize("page_type, submit_form", _PREVIEW_PAGES)
@pytest.mark.usefixtures("rule_registry", "allow_redis", "patch_theme", "with_admin_login")
def test_preview_page_lists_all_hosts_for_user_who_sees_all_in_bi(
    page_type: Callable[[Callable[[], SitesCallback]], AjaxPage],
    submit_form: Callable[[], None],
    ctx: PageContext,
) -> None:
    monitoring = _FakeMonitoring(
        hosts=[_Host("visible host", is_contact=True), _Host("other host", is_contact=False)],
        user_sees_all=True,
    )
    submit_form()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    result = page_type(monitoring.sites_callback).page(ctx)

    assert isinstance(result, dict)
    assert {row["$HOSTNAME$"] for row in result["data"][0]} == {"visible host", "other host"}
