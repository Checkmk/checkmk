#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui import hooks
from cmk.gui.config import Config
from cmk.gui.http import request
from cmk.gui.notifications import ClearFailedNotificationPage
from cmk.gui.pages import PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.output_funnel import output_funnel
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions


@pytest.mark.usefixtures("request_context", "with_admin_login")
def test_confirming_failed_notifications_is_announced_to_the_hook(load_config: Config) -> None:
    announced: list[None] = []

    def record() -> None:
        announced.append(None)

    request.set_var("_confirm", "1")
    request.set_var("acktime", "1000")
    hooks.register_builtin("failed-notifications-acknowledged", record)
    try:
        with output_funnel.plugged():
            ClearFailedNotificationPage().page(
                PageContext(
                    config=load_config,
                    request=request,
                    transactions=transactions,
                    session=session,
                    user_permissions=UserPermissions.from_config(load_config, all_permissions()),
                )
            )
            output_funnel.drain()
    finally:
        hooks.unregister("failed-notifications-acknowledged", record)

    assert announced == [None]
