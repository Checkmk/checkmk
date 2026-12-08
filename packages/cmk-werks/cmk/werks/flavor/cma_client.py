#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Werks of the REST API client of the Checkmk appliance

The client lives in packages/rest-api-client of the appliance repository and is
released to PyPI independently of the appliance firmware, with a version of its
own. Its werks therefore live next to it in packages/rest-api-client/.werks and
take their version from the client, not from the firmware. Run the werk tool
from within packages/rest-api-client to work on them.

The client is only developed on master. To keep the released version of a werk
after the next release, the release process of the client has to burn it into
the werks without one and commit them. Until it does, collect shows such werks
with the then current version.
"""

import datetime
import re
from collections.abc import Mapping
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from cmk.werks.tool import parse_werk
from cmk.werks.tool.config import BaseConfig
from cmk.werks.tool.error import WerkError
from cmk.werks.tool.flavor import MinimalPath
from cmk.werks.tool.load import load_werk_model
from cmk.werks.tool.models import Compatibility, ParsedLevel
from cmk.werks.tool.parse import WerkV3ParseResult

# The directory of the client in the appliance repository, holding its .werks
WERKS_PARENT = "packages/rest-api-client"
# The module defining __version__, relative to WERKS_PARENT
VERSION_FILE = "cmk/appliance/client/api.py"


class Class(Enum):
    FEATURE = "feature"
    FIX = "fix"
    SECURITY = "security"


class CmaClientWerk(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_by_name=True)

    werk_version: Literal["3"] = Field(default="3", alias="__version__")
    id: int
    class_: Class = Field(alias="class")
    component: str
    level: ParsedLevel
    date: datetime.datetime
    compatible: Compatibility
    # The client has no editions. Like the werks of the appliance, its werks are
    # published as part of the community edition, so no werk has to name it.
    edition: Literal["community"] = "community"
    description: str
    title: str
    version: str | None = None

    def to_json_dict(self) -> dict[str, object]:
        return self.model_dump(by_alias=True, mode="json")


def read_client_version(cma_client_dir: MinimalPath) -> str | None:
    """The version of the client"""
    if not (version_file := cma_client_dir / VERSION_FILE).is_file():
        return None
    content = version_file.read_bytes().decode("utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', content, re.MULTILINE)
    return None if match is None else match.group(1)


class CmaClientFlavor:
    name: Literal["cma_client"] = "cma_client"
    config_model = BaseConfig
    # Werks of the client were never written in the v1 format
    v1_defaults: Mapping[str, str] = {}
    version_regex = r"^\d+\.\d+\.\d+$"
    branch_regex = r"^master$"
    werks_parent = WERKS_PARENT

    def load_werk(self, *, file_content: str, file_name: str) -> CmaClientWerk:
        parsed = parse_werk(file_content, file_name, v1_defaults=self.v1_defaults)
        if not isinstance(parsed, WerkV3ParseResult):
            raise WerkError(f"{file_name}: werks of the {self.name} flavor have to be werk v3")
        return load_werk_model(CmaClientWerk, parsed)

    def read_current_version(self, werks_parent_dir: MinimalPath) -> str | None:
        return read_client_version(werks_parent_dir)

    def tag_belongs_to_branch(self, tag_name: str, branch_name: str) -> bool:  # noqa: ARG002
        # The tags of the appliance repository are releases of the firmware,
        # the client has no release tags of its own.
        return False

    def cleanup_branch_name(self, branch_name: str) -> str:
        return branch_name

    def adapt_werk_string(self, werk_string: str, werk_id: int) -> str:  # noqa: ARG002
        return werk_string
