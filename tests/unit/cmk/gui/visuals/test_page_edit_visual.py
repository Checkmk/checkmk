#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus
from typing import cast

import pytest
from bs4 import BeautifulSoup

import cmk.utils.paths
from cmk.ccc.user import UserId
from cmk.gui import visuals
from cmk.gui.dashboard import builtin_dashboards, get_all_dashboards
from cmk.gui.type_defs import VisualContext
from cmk.gui.visuals._page_edit_visual import _visual_spec_single
from cmk.livestatus_client.testing import MockLiveStatusConnection
from tests.testlib.unit.gui.web_test_app import WebTestAppForCMK

_CONTACT_GROUPS_QUERY = "GET contactgroups\nColumns: name alias\n"


def test_visual_spec_single_to_valuespec_keeps_a_well_formed_context() -> None:
    spec = _visual_spec_single("host")

    assert spec.to_valuespec(cast(VisualContext, {"host": {"host": "myhost"}})) == {
        "host": "myhost"
    }


def test_visual_spec_single_to_valuespec_skips_scalar_filter_context() -> None:
    # A context that stores the filter value directly instead of the mapping of HTTP
    # variables the type demands, as written by older versions or by hand editing
    spec = _visual_spec_single("host")

    assert spec.to_valuespec(cast(VisualContext, {"host": "myhost"})) == {}


def _add_user_icon(name: str) -> None:
    icon_dir = cmk.utils.paths.local_web_dir / "htdocs/images/icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    (icon_dir / f"{name}.svg").write_text("<svg/>")


def _save_dashboards(owner: UserId, *names: str) -> None:
    template = builtin_dashboards["simple_problems"]
    # The built-in themes are missing in unit tests, but the edit form validates the icon
    _add_user_icon(str(template["icon"]))
    visuals.save(
        "dashboards",
        {
            (owner, name): template | {"name": name, "owner": owner, "title": f"Dashboard {name}"}
            for name in names
        },
        owner,
    )


def _stored_dashboard_titles(owner: UserId) -> dict[str, str]:
    return {
        name: str(dashboard["title"])
        for (dashboard_owner, name), dashboard in get_all_dashboards().items()
        if dashboard_owner == owner
    }


def _form_fields(page: str, form_name: str) -> dict[str, str]:
    """The fields a browser would submit when the form is sent unchanged"""
    form = BeautifulSoup(page, "html.parser").find("form", attrs={"name": form_name})
    assert form is not None
    fields: dict[str, str] = {}
    for field in form.find_all(["input", "select", "textarea"]):
        name = field.get("name")
        if not isinstance(name, str):
            continue
        if field.name == "select":
            option = field.find("option", selected=True) or field.find("option")
            fields[name] = str(option.get("value", "")) if option else ""
        elif field.name == "textarea":
            fields[name] = field.get_text()
        elif field.get("type") not in ("checkbox", "radio") or field.has_attr("checked"):
            fields[name] = str(field.get("value", "on"))
    return fields


def _id_change_form(
    wsgi_app: WebTestAppForCMK,
    mock_livestatus: MockLiveStatusConnection,
    owner: UserId,
    old_id: str,
    new_id: str,
) -> dict[str, str]:
    mock_livestatus.add_table("contactgroups", [])
    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        edit_page = wsgi_app.get(
            f"/NO_SITE/check_mk/edit_dashboard.py?mode=edit&load_name={old_id}&owner={owner}",
            status=HTTPStatus.OK,
        )
    return _form_fields(edit_page.text, "visual") | {"general_p_name": new_id, "_save": "Save"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_visual_to_one_in_use_keeps_both(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_admin[0]
    _save_dashboards(owner, "test1", "test1b")
    form = _id_change_form(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        logged_in_admin_wsgi_app.post(
            "/NO_SITE/check_mk/edit_dashboard.py", data=form, status=HTTPStatus.OK
        )

    assert _stored_dashboard_titles(owner) == {
        "test1": "Dashboard test1",
        "test1b": "Dashboard test1b",
    }


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_visual_to_one_of_another_user_renames_it(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner, other = with_admin[0], with_user[0]
    _save_dashboards(owner, "test1")
    _save_dashboards(other, "test1b")
    form = _id_change_form(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    logged_in_admin_wsgi_app.post(
        "/NO_SITE/check_mk/edit_dashboard.py", data=form, status=HTTPStatus.OK
    )

    assert _stored_dashboard_titles(owner) == {"test1b": "Dashboard test1"}
