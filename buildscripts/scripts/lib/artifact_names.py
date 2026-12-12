#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Names of the release artifacts and BOM symlinks on the download server

The release jobs, the Docker image rebuild and the Dependency-Track collector depend on these
names: build them only here."""

from typing import Literal

MetaFileExtension = Literal["json", "csv"]


def meta_file_name(edition: str, version: str, extension: MetaFileExtension) -> str:
    return f"check-mk-{edition}-{version}-bill-of-materials.{extension}"


def docker_pseudo_edition(edition: str) -> str:
    """The BOM of an edition's Docker image is published as a pseudo edition"""
    return f"{edition}-docker"


def docker_image_file_name(edition: str, version: str) -> str:
    return f"check-mk-{edition}-docker-{version}.tar.gz"


def docker_bom_file_name(edition: str, version: str) -> str:
    return meta_file_name(docker_pseudo_edition(edition), version, "json")


def latest_alias(branch_version: str | None) -> str:
    """The version part of a "latest" symlink: of a branch, or across all branches (None)"""
    return "latest" if branch_version is None else f"{branch_version}-latest"
