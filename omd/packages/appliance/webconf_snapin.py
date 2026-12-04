#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json
from collections.abc import Callable
from pathlib import Path
from typing import override

import cmk.ccc.version as cmk_version
from cmk.gui.config import Config
from cmk.gui.htmllib.html import html
from cmk.gui.i18n import _
from cmk.gui.sidebar import (
    SidebarSnapin,
    snapin_registry,
)

NAV_MODULES_DIR = Path("/usr/share/cma/webconf/nav_modules")


class NavModulesError(Exception):
    """The navigation modules provided by the appliance firmware could not be loaded"""


class SidebarSnapinCMAWebconf(SidebarSnapin):
    def __init__(
        self,
        nav_modules_dir: Path = NAV_MODULES_DIR,
        is_cma: Callable[[], bool] = cmk_version.is_cma,
    ) -> None:
        self._nav_modules_dir = nav_modules_dir
        self._is_cma = is_cma

    @classmethod
    @override
    def type_name(cls) -> str:
        return "webconf"

    @classmethod
    @override
    def title(cls) -> str:
        return _("Checkmk Appliance")

    @classmethod
    @override
    def description(cls) -> str:
        return _("Access to the Checkmk Appliance Web Configuration")

    @classmethod
    @override
    def allowed_roles(cls) -> list[str]:
        return ["admin"]

    @override
    def show(self, config: Config) -> None:
        if not self._is_cma():
            return

        base_url = "/webconf/"

        self._iconlink(_("Main Menu"), base_url, "home")

        try:
            nav_modules = self._load_nav_modules()
        except NavModulesError as e:
            html.show_error(str(e))
            return

        for module in nav_modules:
            url = base_url + module["page"]
            self._iconlink(module["title"], url, module["icon"])

    def _load_nav_modules(self) -> list[dict[str, str]]:
        """Since CMA 1.5.6 the navigation items are stored in a JSON file"""
        nav_modules_dir = self._nav_modules_dir
        if not nav_modules_dir.exists():
            raise NavModulesError(
                _("Your appliance firmware is too old: %(path)s does not exist")
                % {"path": nav_modules_dir}
            )

        modules = []
        for file_path in sorted(nav_modules_dir.glob("*.json")):
            try:
                navigation_config = json.loads(file_path.read_text())
            except (OSError, ValueError) as e:
                raise NavModulesError(
                    _("Failed to load the navigation from %(path)s: %(error)s")
                    % {"path": file_path, "error": e}
                ) from e

            if not isinstance(navigation_config, list):
                raise NavModulesError(
                    _("The navigation file %(path)s does not contain a list") % {"path": file_path}
                )

            for element in navigation_config:
                if not isinstance(element, dict):
                    raise NavModulesError(
                        _("The navigation file %(path)s contains a non-object element: %(element)s")
                        % {"path": file_path, "element": element}
                    )

                for expected_key in ("icon", "page", "title"):
                    if expected_key not in element:
                        raise NavModulesError(
                            _(
                                "The navigation file %(path)s contains malformed elements: "
                                "%(element)s missing the expected key %(key)s"
                            )
                            % {"path": file_path, "element": element, "key": expected_key}
                        )

                    if not isinstance(element[expected_key], str):
                        raise NavModulesError(
                            _(
                                "The navigation file %(path)s contains malformed elements: "
                                "%(key)s in %(element)s should be a string"
                            )
                            % {"path": file_path, "element": element, "key": expected_key}
                        )

            # Only add the file if it contains the expected keys
            modules += navigation_config

        return modules

    # Our version of iconlink -> the images are located elsewhere
    def _iconlink(self, text: str, url: str, icon: str) -> None:
        html.open_a(class_=["iconlink", "link"], target="main", href=url)
        html.img(f"/webconf/images/icon_{icon}.png", class_=["inline"])
        html.write_text_permissive(text)
        html.close_a()
        html.br()


snapin_registry.register(SidebarSnapinCMAWebconf)
