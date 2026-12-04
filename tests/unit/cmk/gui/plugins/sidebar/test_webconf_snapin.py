#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from bs4 import BeautifulSoup

from cmk.gui.config import Config
from cmk.gui.sidebar import snapin_registry
from cmk.gui.utils.output_funnel import output_funnel
from tests.testlib.unit.utils import reset_registries

if TYPE_CHECKING:
    from webconf_snapin import SidebarSnapinCMAWebconf

pytestmark = pytest.mark.usefixtures("request_context")


@pytest.fixture(name="snapin_class", scope="module")
def fixture_snapin_class() -> Iterator[type["SidebarSnapinCMAWebconf"]]:
    # Importing the snapin registers it. Keep that out of the registry other tests see.
    with reset_registries([snapin_registry]):
        from webconf_snapin import SidebarSnapinCMAWebconf

        yield SidebarSnapinCMAWebconf


def _on_appliance() -> bool:
    return True


def _not_on_appliance() -> bool:
    return False


def _write_modules(path: Path, *modules: tuple[str, str, str]) -> None:
    path.write_text(
        json.dumps([{"page": page, "title": title, "icon": icon} for page, title, icon in modules])
    )


def _render(snapin: "SidebarSnapinCMAWebconf") -> BeautifulSoup:
    with output_funnel.plugged():
        snapin.show(Config())
        return BeautifulSoup(output_funnel.drain(), "html.parser")


def _link_targets(soup: BeautifulSoup) -> list[tuple[str, str]]:
    return [(a.get_text(), str(a["href"])) for a in soup.find_all("a")]


def test_nothing_is_rendered_outside_an_appliance(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    _write_modules(tmp_path / "base.json", ("network.py", "Network", "network"))

    soup = _render(snapin_class(tmp_path, is_cma=_not_on_appliance))

    assert str(soup) == ""


def test_main_menu_is_linked_first(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    _write_modules(tmp_path / "base.json", ("network.py", "Network", "network"))

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert _link_targets(soup)[0] == ("Main Menu", "/webconf/")


def test_each_module_links_to_its_webconf_page_in_the_main_frame(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    _write_modules(
        tmp_path / "base.json",
        ("network.py", "Network", "network"),
        ("firmware.py", "Firmware", "firmware"),
    )

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert _link_targets(soup)[1:] == [
        ("Network", "/webconf/network.py"),
        ("Firmware", "/webconf/firmware.py"),
    ]
    assert {a["target"] for a in soup.find_all("a")} == {"main"}


def test_modules_from_several_files_are_listed_in_file_name_order(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    _write_modules(tmp_path / "20_extra.json", ("backup.py", "Backup", "backup"))
    _write_modules(tmp_path / "10_base.json", ("network.py", "Network", "network"))

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert [title for title, _href in _link_targets(soup)[1:]] == ["Network", "Backup"]


def test_each_link_shows_its_appliance_icon(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    _write_modules(tmp_path / "base.json", ("network.py", "Network", "network"))

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert [str(a.img["src"]) if a.img else None for a in soup.find_all("a")] == [
        "/webconf/images/icon_home.png",
        "/webconf/images/icon_network.png",
    ]


def test_a_malformed_module_file_is_reported_as_error(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    (tmp_path / "base.json").write_text("{not json")

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert soup.find(class_="error") is not None


@pytest.mark.parametrize("key", ["page", "icon", "title"])
def test_a_module_without_an_expected_key_is_reported_as_error(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path, key: str
) -> None:
    example_config = {"page": "network.py", "icon": "network", "title": "Network"}
    del example_config[key]
    (tmp_path / "base.json").write_text(json.dumps([example_config]))

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    error = soup.find(class_="error")
    assert error is not None
    assert f"missing the expected key {key}" in error.get_text()


@pytest.mark.parametrize("key", ["page", "icon", "title"])
def test_a_module_key_is_expected_to_be_str(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path, key: str
) -> None:
    example_config = {"page": "network.py", "icon": "network", "title": "Network"}
    example_config[key] = 1  # type: ignore[assignment]

    (tmp_path / "base.json").write_text(json.dumps([example_config]))

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    error = soup.find(class_="error")
    assert error is not None
    assert key in error.get_text()
    assert "should be a string" in error.get_text()


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("null", id="no-list"),
        pytest.param("[1]", id="no-object-in-list"),
        pytest.param('["icon page title"]', id="string-containing-the-keys"),
    ],
)
def test_module_file_with_unexpected_structure_is_reported_as_error(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path, content: str
) -> None:
    (tmp_path / "base.json").write_text(content)

    soup = _render(snapin_class(tmp_path, is_cma=_on_appliance))

    assert soup.find(class_="error") is not None


def test_a_missing_module_directory_is_reported_as_too_old_firmware(
    snapin_class: type["SidebarSnapinCMAWebconf"], tmp_path: Path
) -> None:
    soup = _render(snapin_class(tmp_path / "missing", is_cma=_on_appliance))

    error = soup.find(class_="error")
    assert error is not None
    assert "firmware is too old" in error.get_text()
