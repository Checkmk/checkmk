#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import traceback
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import cmk.ccc.version as cmk_version
import cmk.utils.paths
from cmk.ccc.user import UserId
from cmk.crypto.password import Password
from cmk.gui.customer import customer_api
from cmk.gui.exceptions import MKUserError
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _
from cmk.gui.log import logger as gui_logger
from cmk.gui.type_defs import UserSpec
from cmk.gui.user_connection_config_types import UserConnectionConfig
from cmk.gui.utils import roles
from cmk.gui.utils.htpasswd import Htpasswd
from cmk.gui.utils.security_log_events import UserManagementEvent
from cmk.utils.security_event import log_security_event

from ._connections import active_connections, get_connection
from ._connector import CredentialFailure
from ._login_timeout import LoginTimeoutStore
from ._user_attribute import UserAttribute
from ._user_spec import new_user_template
from .store import load_cached_profile, load_user, load_users, save_users

auth_logger = gui_logger.getChild("auth")


def _connection_id_of_user(user_id: UserId) -> str | None:
    if not Path.exists(cmk.utils.paths.profile_dir / user_id):
        return None

    user = load_cached_profile(user_id)
    if user is None:
        return None
    return user.get("connector")


def check_credentials(
    username: UserId,
    password: Password,
    user_attributes: Sequence[tuple[str, UserAttribute]],
    user_connections: Sequence[UserConnectionConfig],
    now: datetime,
    default_user_profile: UserSpec,
    *,
    time_based_lock_out_enabled: bool,
    pprint_value: bool,
    debug: bool,
) -> UserId | CredentialFailure:
    """Verify the credentials given by a user using all auth connections"""
    if (
        # Timeout is checked before lockout to prevent username enum as we timeout both real and fake users.
        time_based_lock_out_enabled
        and not roles.is_automation_user(username)
        and (timeout := LoginTimeoutStore().timeout_status(username, request.remote_ip, now))
    ):
        timeout_triggered = (
            CredentialFailure.USER_TIMED_OUT
            if timeout.user_timed_out
            else CredentialFailure.IP_TIMED_OUT
        )
        auth_logger.debug(
            "User '%(user_id)s' is not allowed to login: %(reason)s",
            {"user_id": username, "reason": timeout_triggered.value},
        )
        return timeout_triggered

    user_attribute_connector = _connection_id_of_user(username)

    connections = sorted(
        active_connections(user_connections),
        key=lambda x: x[0] != user_attribute_connector,
    )
    for connection_id, connection in connections:
        #     UserId                -> Login succeeded
        #     CredentialFailure     -> Reason for login failure.
        #     None                  -> Move onto next connector
        result: object = connection.check_credentials(
            username,
            password,
            user_attributes,
            user_connections,
            default_user_profile,
        )

        if result is None:
            continue

        if isinstance(result, CredentialFailure):
            return result

        if result is False:
            return CredentialFailure.INVALID_CREDENTIALS

        try:
            user_id = UserId.parse(result)
        except ValueError:
            auth_logger.warning(
                "The %(connection_id)s connector returned %(result)r instead of a user ID",
                {"connection_id": connection_id, "result": result},
            )
            return CredentialFailure.INVALID_CREDENTIALS

        # Check whether or not the user exists (and maybe create it)
        #
        # We have the cases where users exist "partially"
        # a) The htpasswd file of the site may have a username:pwhash data set
        #    and Checkmk does not have a user entry yet
        #
        # In this situation a user account with the "default profile" should be created
        _create_non_existing_user(
            connection_id,
            user_id,
            user_attributes,
            user_connections,
            now,
            default_user_profile,
            pprint_value=pprint_value,
            debug=debug,
        )

        user_spec = load_user(user_id)
        if not is_customer_user_allowed_to_login(user_id, user_spec):
            # A user not assigned with the current sites customer is not allowed to login
            auth_logger.debug(
                "User '%(user_id)s' is not allowed to login: Invalid customer",
                {"user_id": user_id},
            )
            return CredentialFailure.INVALID_CUSTOMER

        # Now, after successful login (and optional user account creation), check whether or
        # not the user is locked.
        if user_locked(user_id, user_spec):
            auth_logger.debug(
                "User '%(user_id)s' is not allowed to login: Account locked",
                {"user_id": user_id},
            )
            return CredentialFailure.USER_LOCKED

        return user_id

    return CredentialFailure.UNKNOWN_USER


def _create_non_existing_user(
    connection_id: str,
    username: UserId,
    user_attributes: Sequence[tuple[str, UserAttribute]],
    user_connections: Sequence[UserConnectionConfig],
    now: datetime,
    default_user_profile: UserSpec,
    *,
    pprint_value: bool,
    debug: bool,
) -> None:
    # Since user_exists also looks into the htpasswd and treats all users that can be found there as
    # "existing users", we don't care about partially known users here and don't create them ad-hoc.
    # The load_users() method will handle this kind of users (TODO: Consolidate this!).
    # Which makes this function basically relevant for users that authenticate using an LDAP
    # connection and do not exist yet.
    if user_exists(username):
        return  # User exists. Nothing to do...

    users = load_users(lock=True)
    users[username] = new_user_template(connection_id, default_user_profile)
    users[username].setdefault("alias", username)
    save_users(
        users,
        user_attributes,
        user_connections,
        now=now,
        pprint_value=pprint_value,
        call_users_saved_hook=True,
        changed_users=[username],
    )

    # Call the sync function for this new user
    connection = get_connection(connection_id)
    try:
        if connection is None:
            raise MKUserError(
                None,
                _("Invalid user connection: %(connection_id)s") % {"connection_id": connection_id},
            )

        log_security_event(
            UserManagementEvent(
                event="user created",
                affected_user=username,
                acting_user=None,
                connector=connection.type(),
                connection_id=connection_id,
            )
        )

        connection.do_sync(
            add_to_changelog=False,
            only_username=username,
            user_attributes=user_attributes,
            load_users_func=load_users,
            save_users_func=save_users,
            default_user_profile=default_user_profile,
        )
    except Exception as e:
        _show_exception(connection_id, _("Error during sync"), e, debug=debug)


# This function is called very often during regular page loads so it has to be efficient
# even when having a lot of users.
#
# When using the multisite authentication with just by Setup created users it would be
# easy, but we also need to deal with users which are only existant in the htpasswd
# file and don't have a profile directory yet.
def user_exists(username: UserId) -> bool:
    if user_exists_according_to_profile(username):
        return True

    return Htpasswd(cmk.utils.paths.htpasswd_file).exists(username)


def user_exists_according_to_profile(username: UserId) -> bool:
    base_path = cmk.utils.paths.profile_dir / username
    return base_path.joinpath("transids.mk").exists() or base_path.joinpath("serial.mk").exists()


def is_customer_user_allowed_to_login(user_id: UserId, user_spec: UserSpec) -> bool:  # noqa: ARG001
    if cmk_version.edition(cmk.utils.paths.omd_root) is not cmk_version.Edition.ULTIMATEMT:
        return True

    if customer_api().is_global(user_spec.get("customer")):
        return True

    return customer_api().is_current_customer(user_spec.get("customer"))


def _show_exception(connection_id: str, title: str, e: Exception, debug: bool = True) -> None:
    html.show_error(
        "<b>" + connection_id + " - " + title + "</b>"
        "<pre>%s</pre>" % (debug and traceback.format_exc() or e)
    )


def user_locked(user_id: UserId, user_spec: UserSpec) -> bool:  # noqa: ARG001
    return user_spec.get("locked", False)
