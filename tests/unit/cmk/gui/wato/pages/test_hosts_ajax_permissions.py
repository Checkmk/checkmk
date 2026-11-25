#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json

import pytest

from livestatus import SiteConfigurations

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import request
from cmk.gui.logged_in import LoggedInSuperUser
from cmk.gui.pages import AjaxPage, PageContext
from cmk.gui.permissions import all_permissions
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.utils.session import session
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.wato.pages.hosts import (
    PageAjaxAgentReceiverPort,
    PageAjaxDiagCmkAgent,
    PageAjaxDiagSnmp,
    PageAjaxPingHost,
)
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges

_PAGES = [
    pytest.param(PageAjaxPingHost(), id="ping"),
    pytest.param(PageAjaxDiagCmkAgent(), id="agent"),
    pytest.param(PageAjaxDiagSnmp(), id="snmp"),
    pytest.param(PageAjaxAgentReceiverPort(), id="receiver-port"),
]


def _page_context() -> PageContext:
    config = Config()
    return PageContext(
        config=config,
        request=request,
        transactions=transactions,
        session=session,
        user_permissions=UserPermissions.from_config(config, all_permissions()),
    )


def _request_a_local_host() -> None:
    request.set_var("site_id", "NO_SITE")
    request.set_var("ip_or_dns_name", "localhost")
    request.set_var("request", json.dumps({"site_id": "NO_SITE", "host_name": "heute"}))


@pytest.mark.parametrize("page", _PAGES)
@pytest.mark.usefixtures("user_without_permissions")
def test_ajax_page_is_denied_without_permission(page: AjaxPage) -> None:
    _request_a_local_host()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    with pytest.raises(MKAuthException):
        page.page(_page_context())


@pytest.mark.parametrize("page", _PAGES)
@pytest.mark.usefixtures("with_admin_login")
def test_ajax_page_is_denied_without_csrf_token(page: AjaxPage) -> None:
    _request_a_local_host()

    with pytest.raises(MKGeneralException, match="No CSRF token received"):
        page.page(_page_context())


@pytest.mark.parametrize(
    "page",
    [
        pytest.param(PageAjaxDiagCmkAgent(), id="agent"),
        pytest.param(PageAjaxDiagSnmp(), id="snmp"),
    ],
)
@pytest.mark.usefixtures("with_user_login")
def test_diagnose_is_denied_for_a_host_the_user_may_not_read(
    page: AjaxPage, tree: FolderTree
) -> None:
    # Users of the role "user" have "wato.diag_host", but no access to the root folder.
    tree.root_folder().create_hosts(
        [(HostName("heute"), {}, [])],
        pprint_value=False,
        pending_changes=PendingChanges(
            activation_sites=SiteConfigurations({}),
            local_site=SiteId("NO_SITE"),
            acting_user=None,
            store=NoopPendingChangesStore(),
            hooks=(),
        ),
        acting_user=LoggedInSuperUser(),
    )
    _request_a_local_host()
    request.set_var("_csrf_token", session.session_info.csrf_token)

    with pytest.raises(MKAuthException):
        page.page(_page_context())
