#!/usr/bin/env python3
"""Components as defined in a repository's `component_owners/` directory

Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
"""

from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Json, model_validator


class Component(BaseModel):
    component_id: str
    display_name: None | str = None  # will be derived from component_id if not available
    previous_name: None | str = None
    type: Literal["Component", "System", "Process"]
    description: None | str = None
    has_support_component: bool = False
    members_required: int
    code_location: None | Sequence[str]
    external_code_location: None | Sequence[str]
    component_owner_email: str  # component owner as in Jira - is code owner, too
    code_owners_email: Sequence[str]
    product_managers: Sequence[str] = ()
    tier: int | None = None

    @staticmethod
    def component_id_from(display_name: str) -> str:
        """Returns an FS safe, lowercase variant of a display name"""
        return (
            display_name.lower()
            .replace(" - ", "_")
            .replace("/", "_")
            .replace(",", "_")
            .replace(" ", "_")
            .replace("-", "_")
            .replace("&", "_and_")
            .replace("__", "_")
            .replace("__", "_")
        )

    @property
    def name(self) -> str:
        """Returns the display name if given, otherwise derives it from the component_id"""
        return self.display_name or self.display_name_from(self.component_id)

    @staticmethod
    def display_name_from(component_id: str) -> str:
        """To be used only if display name not explicitly given"""
        return component_id.replace("_", " ").title().replace(" And ", " and ")

    @staticmethod
    def sanatized_description(raw_description: str) -> str:
        return "\n".join(
            line
            for raw_line in raw_description.splitlines()
            if (line := raw_line.rstrip()).strip() != "-"
        ).strip()

    def dump_rich(self) -> str:
        description = self.description and self.description.splitlines()[0].strip(" -")
        rich_description = f" / [italic]{description}[/]" if description else ""
        return (
            rf"[bold cyan]{self.name}[/] [gray]\[{self.component_id}][/]"
            f"{rich_description}"
        )

    @model_validator(mode="before")
    @classmethod
    def fix_component_model(cls, obj: Json[dict[str, Any]]) -> Json[dict[str, Any]]:
        if "description" in obj:
            obj["description"] = cls.sanatized_description(obj["description"])
        if "checkmk_component" in obj:
            obj["display_name"] = obj["checkmk_component"]
            del obj["checkmk_component"]
        if "support_component" in obj:
            obj["has_support_component"] = bool(obj["support_component"])
            del obj["support_component"]
        if "number_required" in obj:
            obj["members_required"] = obj["number_required"]
            del obj["number_required"]
        return obj
