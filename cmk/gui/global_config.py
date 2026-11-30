#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pydantic import BaseModel

from cmk.ccc.version import Edition, edition
from cmk.flags.config import flag_names
from cmk.gui.log import logger
from cmk.ruleset_matcher.definition import RuleGroupType
from cmk.utils import paths
from cmk.utils.paths import cloud_config_dir

LOGGER = logger.getChild("global-config")


class GlobalSettings(BaseModel):
    is_activate: set[str]

    def is_activated(self, varname: str) -> bool:
        # Experimental flags are not on the allow list: their lifecycle stage decides whether
        # they show (see cmk.flags.gui.descriptions).
        return (
            edition(paths.omd_root) is not Edition.CLOUD
            or varname in self.is_activate
            or varname in flag_names()
        )


class RuleSetGroup(BaseModel):
    type_: RuleGroupType | None = None
    rule_names: set[str] = set()


class RulespecAllowList(BaseModel):
    rule_groups: list[RuleSetGroup] = []


class GlobalConfig(BaseModel):
    global_settings: GlobalSettings
    rulespec_allow_list: RulespecAllowList


def load_global_config() -> GlobalConfig:
    path = cloud_config_dir / "global-allow-config.json"
    if not path.exists():
        path = cloud_config_dir / "global-config.json"
    try:
        with open(path, encoding="utf-8") as file:
            return GlobalConfig.model_validate_json(file.read())
    except Exception as e:
        if edition(paths.omd_root) is not Edition.CLOUD:
            LOGGER.debug(
                "Failed to load config from %(path)s: %(error)s", {"path": path, "error": e}
            )
        return GlobalConfig(
            global_settings=GlobalSettings(is_activate=set[str]()),
            rulespec_allow_list=RulespecAllowList(),
        )


def get_global_config() -> GlobalConfig:
    return load_global_config()
