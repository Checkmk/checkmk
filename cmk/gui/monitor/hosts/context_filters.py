#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Set
from typing import Literal

from cmk.gui.monitor.legacy_context import (
    build_column_filter_check,
    check_and_keep_tree,
    ContextFilterTranslation,
    FieldsByRole,
    PageFilterModel,
    translate_context,
)
from cmk.gui.monitor.shared import (
    BooleanField,
    FILTER_NODE,
    FilterNode,
    LabelField,
    NameListField,
    NumericField,
    StringField,
)
from cmk.gui.type_defs import FilterName, VisualContext
from cmk.shared_typing.monitoring.page_filter_condition import AllHostsFilterCondition

from ._api._filters import scope_filter_by_site, SiteScopedFilter

type _HostField = (
    StringField
    | NameListField
    | BooleanField
    | NumericField
    | LabelField
    | Literal["site_id", "folder_path", "state", "last_check", "last_state_change"]
)

_PAGE = PageFilterModel(tree=FILTER_NODE, check=scope_filter_by_site)

_PAGE_FOR_LINKS = PageFilterModel(
    tree=FILTER_NODE,
    check=check_and_keep_tree(scope_filter_by_site),
    accepts_shape=build_column_filter_check(frozenset(AllHostsFilterCondition)),
)

_FIELDS: Mapping[FilterName, _HostField | FieldsByRole[_HostField]] = {
    "sites": "site_id",
    "site": "site_id",
    "siteopt": "site_id",
    "host": "name",
    "hostregex": "name",
    "hostalias": "alias",
    "hostnameoralias": {"name": "name", "alias": "alias"},
    "host_address": "address",
    "wato_folder": "folder_path",
    "wato_folders": "folder_path",
    "opthostgroup": "groups",
    "hostgroups": "groups",
    "host_ctc": "contacts",
    "host_ctc_regex": "contacts",
    "opthost_contactgroup": "contact_groups",
    "hoststate": "state",
    "hosts_having_service_problems": {
        "warn": "num_services_warn",
        "crit": "num_services_crit",
        "pending": "num_services_pending",
        "unknown": "num_services_unknown",
    },
    "host_staleness": "stale",
    "host_acknowledged": "acknowledged",
    "host_notifications_enabled": "notifications_enabled",
    "host_in_notification_period": "in_notification_period",
    "host_in_service_period": "in_service_period",
    "host_scheduled_downtime_depth": "in_downtime",
    "host_num_services": "num_services",
    "host_last_check": "last_check",
    "host_last_state_change": "last_state_change",
    "address_family": "tags",
    "address_families": "tags",
    "host_auxtags": "tags",
    "host_tags": "tags",
    "host_labels": "labels",
    "kubernetes_cluster": "labels",
    "kubernetes_namespace": "labels",
    "kubernetes_node": "labels",
    "kubernetes_deployment": "labels",
    "kubernetes_daemonset": "labels",
    "kubernetes_statefulset": "labels",
}


def translate_filters(
    context: VisualContext, *, tag_groups: Set[str] = frozenset()
) -> ContextFilterTranslation[SiteScopedFilter]:
    """``tag_groups`` are the IDs of the configured tag groups."""
    return translate_context(context, _FIELDS, _PAGE, tag_groups=tag_groups)


def translate_filters_for_link(
    context: VisualContext, *, tag_groups: Set[str] = frozenset()
) -> ContextFilterTranslation[FilterNode]:
    """Translate the filters of a legacy view into the tree a link to All hosts carries."""
    return translate_context(context, _FIELDS, _PAGE_FOR_LINKS, tag_groups=tag_groups)
