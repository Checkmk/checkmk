#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Service discovery orchestration.

This module is organized in layers, each with distinct responsibilities:

Layer 1  types.py          pure data types — DiscoverySettings, QualifiedDiscovery, etc.
Layer 2  _autochecks       persistence (reads/writes autocheck .mk files)
         _discover/         stateless plugin-execution engines
         _utils/            configuration/parameter types
Layer 3  _autodiscovery    orchestration — classifies services, writes autochecks
Layer 4  _entrypoints/      top-level workflows (active check, commandline, GUI preview)

Public API is re-exported from this module via __all__.
"""

from ._autochecks import (
    AutocheckServiceWithNodes,
    AutochecksMemoizer,
    AutochecksSerializer,
    AutochecksStore,
    merge_cluster_autochecks,
    remove_autochecks_of_host,
    set_autochecks_for_effective_host,
    set_autochecks_of_cluster,
    set_autochecks_of_real_hosts,
)
from ._autodiscovery import (
    autodiscovery,
    automation_discovery,
    DiscoveryReport,
    get_host_services_by_host_name,
    rediscovery_waiting_since,
    remove_hosts_never_rediscovered,
    TransitionCounter,
)
from ._discover.host_labels import (
    analyse_cluster_labels,
    discover_host_labels,
    HostLabelPlugin,
    is_inventorized,
)
from ._discover.services import analyse_services, discover_services, find_plugins
from ._entrypoints.active_check import execute_check_discovery
from ._entrypoints.commandline import commandline_discovery
from ._entrypoints.preview import CheckPreview, CheckPreviewEntry, get_check_preview
from ._utils.filters import RediscoveryParameters
from ._utils.params import ABCDiscoveryConfig, DiscoveryCheckParameters, get_plugin_parameters
from .types import (
    DiscoveryMode,
    DiscoverySettingFlags,
    DiscoverySettings,
    DiscoveryValueSpecModel,
    QualifiedDiscovery,
)

__all__ = [
    "analyse_cluster_labels",
    "analyse_services",
    "AutocheckServiceWithNodes",
    "AutochecksMemoizer",
    "AutochecksSerializer",
    "AutochecksStore",
    "autodiscovery",
    "automation_discovery",
    "CheckPreview",
    "CheckPreviewEntry",
    "ABCDiscoveryConfig",
    "commandline_discovery",
    "discover_host_labels",
    "is_inventorized",
    "discover_services",
    "DiscoveryCheckParameters",
    "DiscoveryMode",  # in the process of being replaced by DiscoverySettings
    "DiscoverySettings",
    "DiscoverySettingFlags",
    "DiscoveryValueSpecModel",
    "DiscoveryReport",
    "execute_check_discovery",
    "find_plugins",
    "get_check_preview",
    "get_plugin_parameters",
    "get_host_services_by_host_name",
    "HostLabelPlugin",
    "QualifiedDiscovery",
    "RediscoveryParameters",
    "rediscovery_waiting_since",
    "remove_autochecks_of_host",
    "remove_hosts_never_rediscovered",
    "TransitionCounter",
    "set_autochecks_of_cluster",
    "set_autochecks_of_real_hosts",
    "set_autochecks_for_effective_host",
    "merge_cluster_autochecks",
]
