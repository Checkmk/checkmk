#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The versions of the Nutanix v4 API the agent can read

Nutanix versions each namespace of the API (clustermgmt, vmm, ...) on its own, and the version
is part of the path: clustermgmt/v4.0/config/clusters. The agent names its endpoints without
the version (clustermgmt/config/clusters), and the client inserts the version of the namespace.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Protocol


class ApiNamespace(StrEnum):
    """The namespaces of the API the agent reads"""

    CLUSTERMGMT = "clustermgmt"
    DATAPOLICIES = "datapolicies"
    DATAPROTECTION = "dataprotection"
    MONITORING = "monitoring"
    VMM = "vmm"


# Newest first. Add a version only after checking its spec against the fields the agent reads:
# a newer version can rename or remove them.
API_VERSIONS: Mapping[ApiNamespace, Sequence[str]] = {
    ApiNamespace.CLUSTERMGMT: ("v4.4", "v4.3", "v4.2", "v4.1", "v4.0"),
    ApiNamespace.DATAPOLICIES: ("v4.3", "v4.2", "v4.1", "v4.0"),
    ApiNamespace.DATAPROTECTION: ("v4.4", "v4.3", "v4.2", "v4.1", "v4.0"),
    ApiNamespace.MONITORING: ("v4.3", "v4.2", "v4.1", "v4.0"),
    ApiNamespace.VMM: ("v4.3", "v4.2", "v4.1", "v4.0"),
}

NEWEST_VERSIONS: Mapping[ApiNamespace, str] = {
    namespace: versions[0] for namespace, versions in API_VERSIONS.items()
}


def versioned_path(path: str, versions: Mapping[ApiNamespace, str]) -> str:
    """clustermgmt/config/clusters -> clustermgmt/v4.0/config/clusters"""
    namespace, endpoint = path.split("/", 1)
    return f"{namespace}/{versions[ApiNamespace(namespace)]}/{endpoint}"


class VersionProbe(Protocol):
    def has_version(self, path: str, version: str) -> bool: ...


def newest_version(probe: VersionProbe, path: str, versions: Sequence[str]) -> str:
    """The newest of the versions (newest first) that Prism Central offers for the namespace of
    the path. Nutanix has no call that lists the versions, so each one is asked for, except the
    oldest: it is used if Prism Central offers none of the others."""
    return next(
        (version for version in versions[:-1] if probe.has_version(path, version)), versions[-1]
    )
