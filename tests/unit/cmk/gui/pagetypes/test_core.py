#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import pytest
from bs4 import BeautifulSoup

import cmk.utils.paths
from cmk.ccc.user import UserId
from cmk.gui.pagetypes import OverridableInstances, PagetypeTopics
from cmk.gui.utils.roles import UserPermissions
from cmk.livestatus_client.testing import MockLiveStatusConnection
from tests.testlib.unit.gui.web_test_app import WebTestAppForCMK

_CONTACT_GROUPS_QUERY = "GET contactgroups\nCache: reload\nColumns: name alias\n"


def _add_user_icon(name: str) -> None:
    icon_dir = cmk.utils.paths.local_web_dir / "htdocs/images/icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    (icon_dir / f"{name}.svg").write_text("<svg/>")


def _save_topics(owner: UserId, *names: str) -> None:
    instances: OverridableInstances[PagetypeTopics] = OverridableInstances()
    for name in names:
        instances.add_page(
            PagetypeTopics.deserialize(
                {
                    "name": name,
                    "title": f"Topic {name}",
                    "description": "",
                    "owner": owner,
                    "public": False,
                    "hidden": False,
                    "icon_name": "my_icon",
                    "sort_index": 99,
                    "max_entries": 10,
                    "hide": False,
                }
            )
        )
    PagetypeTopics.save_user_instances(instances, UserPermissions({}, {}, {}, []), owner=owner)


def _stored_topic_titles(owner: UserId) -> dict[str, str]:
    return {
        page.name(): page.title()
        for page in PagetypeTopics.load().instances()
        if page.owner() == owner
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


def _change_id(
    wsgi_app: WebTestAppForCMK,
    mock_livestatus: MockLiveStatusConnection,
    owner: UserId,
    old_id: str,
    new_id: str,
) -> None:
    mock_livestatus.add_table("contactgroups", [])
    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        edit_page = wsgi_app.get(
            f"/NO_SITE/check_mk/edit_pagetype_topic.py?mode=edit&load_name={old_id}&owner={owner}",
            status=HTTPStatus.OK,
        )
    fields = _form_fields(edit_page.text, "edit") | {"_p_name": new_id, "_save": "Save"}

    mock_livestatus.expect_query(_CONTACT_GROUPS_QUERY)
    with mock_livestatus():
        wsgi_app.post("/NO_SITE/check_mk/edit_pagetype_topic.py", data=fields, status=HTTPStatus.OK)


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_renames_it(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_admin[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "old_id")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "old_id", "new_id")

    assert set(_stored_topic_titles(owner)) == {"new_id"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_to_one_in_use_keeps_both_pages(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_admin[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1", "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1": "Topic test1", "test1b": "Topic test1b"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_page_to_one_of_another_user_renames_it(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_admin: tuple[UserId, str],
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner, other = with_admin[0], with_user[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1")
    _save_topics(other, "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1b": "Topic test1"}


@pytest.mark.usefixtures("suppress_license_expiry_header", "patch_theme", "suppress_license_banner")
def test_changing_the_id_of_a_foreign_page_to_one_its_owner_uses_keeps_both_pages(
    logged_in_admin_wsgi_app: WebTestAppForCMK,
    with_user: tuple[UserId, str],
    mock_livestatus: MockLiveStatusConnection,
) -> None:
    owner = with_user[0]
    _add_user_icon("my_icon")
    _save_topics(owner, "test1", "test1b")

    _change_id(logged_in_admin_wsgi_app, mock_livestatus, owner, "test1", "test1b")

    assert _stored_topic_titles(owner) == {"test1": "Topic test1", "test1b": "Topic test1b"}
