#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import get_args, Literal

from cmk.werks.flavor.cma_client import CmaClientFlavor
from cmk.werks.flavor.cmk import CmkFlavor, load_werk, V1_DEFAULTS
from cmk.werks.flavor.cmk.config import CmkConfig
from cmk.werks.flavor.cmk.models import WerkV3
from cmk.werks.flavor.cmk.version import read_current_version as read_cmk_version
from cmk.werks.flavor.cmk.version import version_from_defines_make, VERSION_REGEX

from .config import BaseConfig, read_config
from .flavor import Flavor, MinimalPath


@dataclass(frozen=True)
class _LegacyFlavor:
    """A flavor that still uses the Checkmk werk model"""

    name: str
    branch_regex: str
    read_current_version: Callable[[MinimalPath], str | None]
    tag_belongs_to_branch: Callable[[str, str], bool]
    version_regex: str = VERSION_REGEX
    config_model: type[BaseConfig] = CmkConfig
    werks_parent: str = ""

    @property
    def v1_defaults(self) -> Mapping[str, str]:
        return V1_DEFAULTS

    def load_werk(self, *, file_content: str, file_name: str) -> WerkV3:
        return load_werk(file_content=file_content, file_name=file_name)

    def cleanup_branch_name(self, branch_name: str) -> str:
        return branch_name

    def adapt_werk_string(self, werk_string: str, werk_id: int) -> str:  # noqa: ARG002
        return werk_string


def _read_cma_version(werks_parent_dir: MinimalPath) -> str | None:
    if not (cma_defines := werks_parent_dir / "cma-defines").is_file():
        return None
    return version_from_defines_make(cma_defines.read_bytes())


def _read_kube_version(werks_parent_dir: MinimalPath) -> str | None:
    if not (config := werks_parent_dir / ".werks/config").is_file():
        return None
    first_line = config.read_bytes().decode("utf-8").split("\n", 1)[0]
    if not first_line.startswith('current_version = "'):
        return None
    return first_line.split("=", 1)[1].strip('" ')


def _cma_tag_belongs_to_branch(tag_name: str, branch_name: str) -> bool:
    return re.fullmatch(rf"v{re.escape(branch_name)}\.\d+", tag_name) is not None


def _kube_tag_belongs_to_branch(tag_name: str, branch_name: str) -> bool:
    # the version branch 1.0.0 holds all releases 1.x.y
    major_version = branch_name.split(".", maxsplit=1)[0]
    return re.fullmatch(rf"v{re.escape(major_version)}\.\d+\.\d+", tag_name) is not None


def _no_tag_belongs_to_branch(tag_name: str, branch_name: str) -> bool:  # noqa: ARG001
    return False


FlavorName = Literal["cmk", "cma", "cma_client", "checkmk_kube_agent", "cloudmk"]
FLAVOR_NAMES = sorted(get_args(FlavorName))


def get_flavor(name: str) -> Flavor:
    match name:
        case "cmk":
            return CmkFlavor()
        case "cma":
            return _LegacyFlavor(
                "cma", r"^(master$|\d+\.\d+$)", _read_cma_version, _cma_tag_belongs_to_branch
            )
        case "cma_client":
            return CmaClientFlavor()
        case "checkmk_kube_agent":
            return _LegacyFlavor(
                "checkmk_kube_agent",
                r"^(main$|\d+\.\d+\.\d+)",
                _read_kube_version,
                _kube_tag_belongs_to_branch,
            )
        case "cloudmk":
            return _LegacyFlavor("cloudmk", r"^main$", read_cmk_version, _no_tag_belongs_to_branch)
        case _:
            raise ValueError(f"Unknown flavor {name!r}, expected one of {', '.join(FLAVOR_NAMES)}")


def load_config(werk_config: Path, repo_root: Path) -> BaseConfig:
    data = read_config(werk_config)
    if (name := data.get("flavor")) not in FLAVOR_NAMES:
        raise ValueError(
            f"{werk_config}: 'flavor' has to be one of {', '.join(FLAVOR_NAMES)}, got {name!r}"
        )
    flavor = get_flavor(str(name))
    return flavor.config_model.model_validate(
        data,
        context={"current_version": flavor.read_current_version(repo_root)},
    )
