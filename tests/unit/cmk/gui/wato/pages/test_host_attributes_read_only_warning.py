#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import shutil
from collections.abc import Iterator, Mapping
from typing import Literal

import bs4
import pytest

from cmk.ccc.hostaddress import HostName
from cmk.ccc.user import UserId
from cmk.fields import String
from cmk.gui.config import active_config
from cmk.gui.fields import Field
from cmk.gui.utils.html import HTML
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.valuespec import TextInput, ValueSpec
from cmk.gui.wato.pages._host_attributes import configure_attributes
from cmk.gui.watolib.host_attributes import (
    ABCHostAttributeValueSpec,
    host_attribute_registry,
    HOST_ATTRIBUTE_TOPIC_BASIC_SETTINGS,
    HostAttributes,
    HostAttributeTopic,
)
from cmk.gui.watolib.hosts_and_folders import Folder, folder_tree, Host
from cmk.utils.global_ident_type import GlobalIdent

WARNING = "Test read-only warning"
# Stands in for an owner that gets no warning, like the telemetry metrics DCD connection.
EXEMPT_OWNER = "exempt"


class _WarningTestAttribute(ABCHostAttributeValueSpec):
    def __init__(self, *, editable: bool = True, may_edit: bool = True) -> None:
        self._editable = editable
        self._may_edit = may_edit
        self.calls: list[tuple[object, GlobalIdent | None]] = []

    def name(self) -> str:
        return "warning_test"

    def title(self) -> str:
        return "Warning test"

    def topic(self) -> HostAttributeTopic:
        return HOST_ATTRIBUTE_TOPIC_BASIC_SETTINGS

    def show_in_folder(self) -> bool:
        return True

    def openapi_field(self) -> Field:
        return String()

    def valuespec(self) -> ValueSpec[str]:
        return TextInput()

    def editable(self) -> bool:
        return self._editable

    def may_edit(self) -> bool:
        return self._may_edit

    def read_only_warning(self, value: object, locked_by: GlobalIdent | None) -> HTML | None:
        self.calls.append((value, locked_by))
        if locked_by is not None and locked_by["instance_id"] == EXEMPT_OWNER:
            return None
        return HTML.without_escaping(WARNING)


@pytest.fixture(name="warning_attribute")
def fixture_warning_attribute() -> Iterator[None]:
    host_attribute_registry.register(_WarningTestAttribute)
    try:
        yield
    finally:
        host_attribute_registry.unregister("warning_test")


@pytest.fixture(name="clean_tree")
def fixture_clean_tree(request_context: None, with_admin_login: UserId) -> Iterator[None]:
    tree = folder_tree()
    tree.invalidate_caches()
    try:
        yield
    finally:
        shutil.rmtree(tree.root_folder().filesystem_path(), ignore_errors=True)
        os.makedirs(tree.root_folder().filesystem_path())


def _attributes(**attributes: object) -> HostAttributes:
    return attributes  # type: ignore[return-value]


def _text_of(page: str, element_id: str) -> str:
    element = bs4.BeautifulSoup(page, "lxml").find(id=element_id)
    assert element is not None
    return element.text


def _render_form(
    attribute: _WarningTestAttribute,
    *,
    new: bool,
    hosts: Mapping[str, Host | Folder | None],
    for_what: Literal["host", "folder", "bulk"],
    parent: Folder,
    myself: Folder | None = None,
) -> str:
    # Rendered without the edit pages, which need a running site.
    with output_funnel.plugged():
        configure_attributes(
            {"warning_test": attribute},
            new=new,
            hosts=hosts,
            for_what=for_what,
            parent=parent,
            aux_tags_by_tag={},
            config=active_config,
            myself=myself,
        )
        return output_funnel.drain()


def _create_host(
    folder: Folder,
    *,
    name: str = "locked",
    value: str = "x",
    owner: str | None = "c",
    locked_attributes: list[str] | None = None,
) -> Host:
    lock = (
        {}
        if owner is None
        else {
            # Stored as tuple, as written by the DCD.
            "locked_by": ("NO_SITE", "dcd", owner),
            "locked_attributes": locked_attributes or [],
        }
    )
    folder.create_hosts(
        [(HostName(name), _attributes(warning_test=value, **lock), None)],
        pprint_value=False,
        use_git=False,
    )
    return folder.load_host(HostName(name))


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_warning_in_value_div_of_locked_value() -> None:
    root = folder_tree().root_folder()
    host = _create_host(root, locked_attributes=["warning_test"])
    attribute = _WarningTestAttribute()

    form = _render_form(attribute, new=False, hosts={"locked": host}, for_what="host", parent=root)

    assert attribute.calls == [
        ("x", GlobalIdent(site_id="NO_SITE", program_id="dcd", instance_id="c"))
    ]
    # Inside the value DIV, the visibility logic hides it with its row attr_warning_test.
    assert WARNING in _text_of(form, "attr_visible_warning_test")


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_warning_on_read_only_value_of_other_lock() -> None:
    root = folder_tree().root_folder()
    host = _create_host(root, locked_attributes=["alias"])
    attribute = _WarningTestAttribute(editable=False)

    form = _render_form(attribute, new=False, hosts={"locked": host}, for_what="host", parent=root)

    # The host is locked, but not this attribute.
    assert attribute.calls == [("x", None)]
    assert WARNING in _text_of(form, "attr_visible_warning_test")


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_warning_on_value_user_may_not_edit() -> None:
    root = folder_tree().root_folder()
    host = _create_host(root, owner=None)
    attribute = _WarningTestAttribute(may_edit=False)

    form = _render_form(attribute, new=False, hosts={"locked": host}, for_what="host", parent=root)

    assert attribute.calls == [("x", None)]
    assert WARNING in _text_of(form, "attr_visible_warning_test")


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_warning_on_read_only_folder_value() -> None:
    root = folder_tree().root_folder()
    folder = root.create_subfolder(
        "sub", "sub", _attributes(warning_test="x"), pprint_value=False, use_git=False
    )
    attribute = _WarningTestAttribute(editable=False)

    form = _render_form(
        attribute,
        new=False,
        hosts={"folder": folder},
        for_what="folder",
        parent=root,
        myself=folder,
    )

    assert attribute.calls == [("x", None)]
    assert WARNING in _text_of(form, "attr_visible_warning_test")


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_bulk_warning_if_any_host_warns() -> None:
    root = folder_tree().root_folder()
    exempt = _create_host(
        root, name="exempt", owner=EXEMPT_OWNER, locked_attributes=["warning_test"]
    )
    other = _create_host(root, name="other", locked_attributes=["warning_test"])
    attribute = _WarningTestAttribute()

    form = _render_form(
        attribute,
        new=False,
        hosts={"exempt": exempt, "other": other},
        for_what="bulk",
        parent=root,
    )

    assert WARNING in _text_of(form, "attr_visible_warning_test")


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_no_bulk_warning_if_all_hosts_exempt() -> None:
    root = folder_tree().root_folder()
    hosts = {
        name: _create_host(root, name=name, owner=EXEMPT_OWNER, locked_attributes=["warning_test"])
        for name in ("a", "b")
    }
    attribute = _WarningTestAttribute()

    form = _render_form(attribute, new=False, hosts=hosts, for_what="bulk", parent=root)

    # Both hosts have the same owner, so the hook runs only once.
    assert len(attribute.calls) == 1
    assert WARNING not in form


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_no_bulk_warning_on_differing_values() -> None:
    root = folder_tree().root_folder()
    hosts = {
        name: _create_host(root, name=name, value=name, locked_attributes=["warning_test"])
        for name in ("a", "b")
    }
    attribute = _WarningTestAttribute()

    # No value is shown, only that the values differ.
    form = _render_form(attribute, new=False, hosts=hosts, for_what="bulk", parent=root)

    assert attribute.calls == []
    assert WARNING not in form


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_no_warning_on_editable_folder_value() -> None:
    root = folder_tree().root_folder()
    folder = root.create_subfolder(
        "sub", "sub", _attributes(warning_test="x"), pprint_value=False, use_git=False
    )
    attribute = _WarningTestAttribute()

    form = _render_form(
        attribute,
        new=False,
        hosts={"folder": folder},
        for_what="folder",
        parent=root,
        myself=folder,
    )

    assert attribute.calls == []
    assert WARNING not in form


@pytest.mark.usefixtures("warning_attribute", "clean_tree", "patch_theme")
def test_no_warning_on_clone_of_locked_host() -> None:
    root = folder_tree().root_folder()
    host = _create_host(root, locked_attributes=["warning_test"])
    attribute = _WarningTestAttribute()

    # Cloning keeps the lock, but renders the value as editable input.
    form = _render_form(attribute, new=True, hosts={"locked": host}, for_what="host", parent=root)

    assert attribute.calls == []
    assert WARNING not in form
