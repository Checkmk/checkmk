#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Sequence
from http import HTTPStatus

from cmk.ccc.site import omd_site
from cmk.events.notify_types import EventRule, NotificationRuleID
from cmk.gui.i18n import _
from cmk.gui.logged_in import LoggedInUser
from cmk.gui.openapi.framework import ApiContext
from cmk.gui.openapi.utils import ProblemException
from cmk.gui.user_sites import activation_sites
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.notifications import need_notification_write_permissions
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.web.utils import permission_verification as permissions

RO_PERMISSIONS = permissions.AllPerm(
    [
        permissions.Perm("wato.use"),
        permissions.AnyPerm(
            [
                permissions.Perm("wato.notifications"),
                permissions.Perm("wato.seeall"),
            ]
        ),
        permissions.PrefixPerm("notification_plugin"),
    ]
)
RW_PERMISSIONS = permissions.AllPerm(
    [
        permissions.Perm("wato.use"),
        permissions.Perm("wato.edit"),
        permissions.Perm("wato.notifications"),
        permissions.Perm("wato.see_all_folders"),
        permissions.PrefixPerm("notification_plugin"),
    ]
)


def need_rule_write_permissions(user: LoggedInUser) -> None:
    need_notification_write_permissions(user)
    user.need_permission("wato.see_all_folders")


def index_of_notification_rule(rules: Sequence[EventRule], rule_id: NotificationRuleID) -> int:
    for index, rule in enumerate(rules):
        if rule["rule_id"] == rule_id:
            return index
    raise ProblemException(
        status=HTTPStatus.NOT_FOUND,
        title=_("The requested notification rule was not found"),
        detail=_("The rule_id %(rule_id)s does not exist.") % {"rule_id": rule_id},
    )


def make_pending_changes(api_context: ApiContext) -> PendingChanges:
    return PendingChanges(
        activation_sites=activation_sites(api_context.config.sites),
        local_site=omd_site(),
        acting_user=api_context.user.id,
        store=PendingChangesStore(),
        hooks=(
            make_audit_log_change_hook(use_git=api_context.config.wato_use_git),
            index_update_change_hook,
        ),
    )
