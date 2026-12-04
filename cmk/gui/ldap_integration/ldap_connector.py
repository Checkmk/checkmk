#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="type-arg"

# TODO FIXME: Change attribute sync plug-ins to classes. The current dict
# based approach is not very readable. Classes/objects make it a lot
# easier to understand the mechanics.

# TODO: Move low level LDAP actions to helper class

# TODO: Think about some subclassing for the different directory types.
# This would make some code a lot easier to understand.

# TODO: Change ldap bytes_mode to False and remove all decoding stuff from
# the ldap connector code.

#   .--Declarations--------------------------------------------------------.
#   |       ____            _                 _   _                        |
#   |      |  _ \  ___  ___| | __ _ _ __ __ _| |_(_) ___  _ __  ___        |
#   |      | | | |/ _ \/ __| |/ _` | '__/ _` | __| |/ _ \| '_ \/ __|       |
#   |      | |_| |  __/ (__| | (_| | | | (_| | |_| | (_) | | | \__ \       |
#   |      |____/ \___|\___|_|\__,_|_|  \__,_|\__|_|\___/|_| |_|___/       |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | Some basic declarations and module loading etc.                      |
#   '----------------------------------------------------------------------'


import contextlib
import copy
import shutil
import time
import traceback
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast, Literal, override

# "unused-ignore" is needed because rules_mypy and the IDEs behave differently
# See https://tribe29.slack.com/archives/C01EA6ZBG58/p1753888028549459
import ldap  # type: ignore[import-untyped,unused-ignore]
import ldap.filter  # type: ignore[import-untyped,unused-ignore]
from ldap import (  # type: ignore[attr-defined,unused-ignore]
    CONTROL_PAGEDRESULTS,
    FILTER_ERROR,
    INAPPROPRIATE_AUTH,
    INVALID_CREDENTIALS,
    LDAPError,
    LOCAL_ERROR,
    NO_SUCH_OBJECT,
    OPT_REFERRALS,
    OPT_X_TLS_CACERTFILE,
    OPT_X_TLS_CRL_NONE,
    OPT_X_TLS_CRLCHECK,
    OPT_X_TLS_NEWCTX,
    SCOPE_BASE,
    SCOPE_ONELEVEL,
    SCOPE_SUBTREE,
    SERVER_DOWN,
    SIZELIMIT_EXCEEDED,
    TIMEOUT,
)
from ldap.controls import (  # type: ignore[import-untyped,unused-ignore]
    SimplePagedResultsControl,
)

import cmk.utils.paths
from cmk.ccc import store
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from cmk.crypto.password import Password
from cmk.gui import hooks, log
from cmk.gui.config import active_config
from cmk.gui.customer import customer_api
from cmk.gui.exceptions import MKUserError
from cmk.gui.htmllib.html import html
from cmk.gui.i18n import _
from cmk.gui.logged_in import user as logged_in_user
from cmk.gui.site_config import has_distributed_setup_remote_sites
from cmk.gui.type_defs import QuarantineInfo, Users, UserSpec
from cmk.gui.user_connection_config_types import (
    ActivePlugins,
    Discover,
    Fixed,
    GroupsToAttributes,
    GroupsToContactGroups,
    GroupsToRoles,
    GroupsToSync,
    LDAPUserConnectionConfig,
    SyncAttribute,
    UserConnectionConfig,
)
from cmk.gui.userdb import (
    effective_authentication_connections,
    get_connection,
    get_ldap_connections,
)
from cmk.gui.userdb._connector import (
    CheckCredentialsResult,
    ConnectorType,
    CredentialFailure,
    LoadUsersFunction,
    SaveUsersFunction,
    UserConnector,
    UserConnectorRegistry,
)
from cmk.gui.userdb._roles import load_roles
from cmk.gui.userdb._user_attribute import get_user_attributes, UserAttribute
from cmk.gui.userdb._user_spec import add_internal_attributes, new_user_template
from cmk.gui.userdb._user_sync_config import effective_user_attribute_sync_connections
from cmk.gui.userdb.store import (
    load_cached_profile,
    load_users,
    release_users_lock,
    save_users,
)
from cmk.gui.utils.security_log_events import UserManagementEvent
from cmk.gui.valuespec import (
    CascadingDropdown,
    CascadingDropdownChoice,
    Dictionary,
    DictionaryEntry,
    DropdownChoice,
    FixedValue,
    LDAPDistinguishedName,
    ListChoice,
    ListOf,
    MigrateNotUpdated,
    TextInput,
    Tuple,
)
from cmk.gui.watolib.groups_io import load_contact_group_information
from cmk.utils import password_store
from cmk.utils.macros import replace_macros_in_str
from cmk.utils.security_event import log_security_event
from cmk.web.utils import escaping
from cmk.web.utils.html import HTML


def register(
    user_connector_registry: UserConnectorRegistry,
) -> None:
    user_connector_registry.register(LDAPUserConnector)

    ldap_attribute_plugin_registry.register(LDAPAttributePluginMail())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginAlias())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginAuthExpire())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginPager())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginGroupsToContactgroups())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginGroupAttributes())
    ldap_attribute_plugin_registry.register(LDAPAttributePluginGroupsToRoles())


# LDAP attributes are case insensitive, we only use lower case!
# Please note: This are only default values. The user might override this
# by configuration.
ldap_attr_map = {
    "ad": {
        "user_id": "samaccountname",
        "pw_changed": "pwdlastset",
    },
    "openldap": {
        "user_id": "uid",
        "pw_changed": "pwdchangedtime",
        # group attributes
        "member": "uniquemember",
    },
    "389directoryserver": {
        "user_id": "uid",
        "pw_changed": "krbPasswordExpiration",
        # group attributes
        "member": "member",
    },
}

# LDAP attributes are case insensitive, we only use lower case!
# Please note: This are only default values. The user might override this
# by configuration.
ldap_filter_map = {
    "ad": {
        "users": "(&(objectclass=user)(objectcategory=person))",
        "groups": "(objectclass=group)",
    },
    "openldap": {
        "users": "(objectclass=person)",
        "groups": "(objectclass=groupOfUniqueNames)",
    },
    "389directoryserver": {
        "users": "(objectclass=person)",
        "groups": "(objectclass=groupOfUniqueNames)",
    },
}


def logged_in_user_id() -> UserId | None:
    """LDAP user sync within a REST-API context can happen before the user session
    is created which would cause a crash when trying to get the logged in user id."""
    try:
        return logged_in_user.id
    except AttributeError, AssertionError:
        return None


class MKLDAPException(MKGeneralException):
    pass


LdapUsername = str  # the UserId, but after stripping the potential suffix


DistinguishedName = str
SearchResult = list[tuple[DistinguishedName, dict[str, list[str]]]]
GroupMemberships = dict[DistinguishedName, dict[str, str | list[str]]]
LDAPUserSpec = dict[str, list[str]]


# .
#   .--UserConnector-------------------------------------------------------.
#   | _   _                ____                            _               |
#   || | | |___  ___ _ __ / ___|___  _ __  _ __   ___  ___| |_ ___  _ __   |
#   || | | / __|/ _ \ '__| |   / _ \| '_ \| '_ \ / _ \/ __| __/ _ \| '__|  |
#   || |_| \__ \  __/ |  | |__| (_) | | | | | | |  __/ (__| || (_) | |     |
#   | \___/|___/\___|_|   \____\___/|_| |_|_| |_|\___|\___|\__\___/|_|     |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | This class realizes the ldap connection and communication            |
#   '----------------------------------------------------------------------'


def _get_ad_locator() -> Any:
    # "unused-ignore" is needed because rules_mypy and the IDEs behave differently
    # See https://tribe29.slack.com/archives/C01EA6ZBG58/p1753888028549459
    import activedirectory  # type: ignore[import-untyped,unused-ignore]  # ruff: ignore[import-outside-top-level]
    from activedirectory.protocol import (  # type: ignore[import-untyped,unused-ignore]  # ruff: ignore[import-outside-top-level]
        netlogon,
    )

    class FasterDetectLocator(activedirectory.Locator):  # type: ignore[misc,name-defined,unused-ignore]
        @override
        def _detect_site(self, domain: Any) -> str | None:
            """Detect our site using the netlogon protocol.
            This modified function only changes the number of parallel queried servers from 3 to 60
            """
            self.m_logger.debug("detecting site")
            query = "_ldap._tcp.%s" % domain.lower()
            answer = self._dns_query(query, "SRV")
            servers = self._order_dns_srv(answer)
            addresses = self._extract_addresses_from_srv(servers)
            replies = []
            client = netlogon.Client()
            max_servers_parallel = 60
            for i in range(0, len(addresses), max_servers_parallel):
                for addr in addresses[i : i + max_servers_parallel]:
                    self.m_logger.debug("NetLogon query to %(address)s", {"address": addr[0]})
                    try:
                        client.query(addr, domain)
                    except Exception:
                        continue
                replies += client.call()
                self.m_logger.debug("%(reply_count)d replies", {"reply_count": len(replies)})
                if len(replies) >= 1:
                    break
            if not replies:
                self.m_logger.error("could not detect site")
                return None
            found_sites: dict[str, int] = {}
            for reply in replies:
                try:
                    found_sites[reply.client_site] += 1
                except KeyError:
                    found_sites[reply.client_site] = 1
            sites_list = [(value, key) for key, value in found_sites.items()]
            sites_list.sort()
            self.m_logger.debug("site detected as %(site)s", {"site": sites_list[-1][1]})
            return str(sites_list[0][1])

    return FasterDetectLocator()


# astrein: disable=unused-private-name
def _show_exception(connection_id: str, title: str, e: Exception, debug: bool = True) -> None:
    with contextlib.suppress(AttributeError):
        html.show_error(
            "<b>" + connection_id + " - " + title + "</b>"
            "<pre>%s</pre>" % (debug and traceback.format_exc() or e)
        )


@dataclass
class SyncUsersResult:
    fetched_users: dict[LdapUsername, FetchedLDAPUser]
    sync_start_time: float
    changes: list[str] = field(default_factory=list)
    has_changed_passwords: bool = False
    profiles_to_synchronize: dict[UserId, UserSpec] = field(default_factory=dict)
    security_events: list[UserManagementEvent] = field(default_factory=list)
    deleted_users: list[UserId] = field(default_factory=list)


def _is_saml_connector(connector_id: str | None) -> bool:
    if not connector_id:
        return False
    connection = get_connection(connector_id)
    return connection is not None and connection.type() == ConnectorType.SAML2


def _reset_attributes_managed_by_connection(
    user_spec: UserSpec,
    managing_connector_id: str,
    user_attributes: Sequence[tuple[str, UserAttribute]],
    default_user_profile: UserSpec,
) -> None:
    """Drop profile attributes that the previous connection managed.

    When an LDAP connector takes a user over from another connection (CMK-33824,
    e.g. SAML), the attribute values written by the previous connection must not
    linger if the LDAP connection does not re-provide them. Attributes that the
    site default profile defines are reset to that default; the rest are removed
    entirely. The LDAP sync plug-ins then overlay the LDAP-derived values as for
    any other LDAP-managed user.

    The user's identity (``user_id``) and credentials (``password``) are left
    untouched.
    """
    if (connection := get_connection(managing_connector_id)) is None:
        return
    spec = cast(dict[str, object], user_spec)
    default = cast(dict[str, object], default_user_profile)
    for attr in connection.locked_attributes(user_attributes):
        if attr in ("password", "user_id"):
            continue
        if attr in default:
            spec[attr] = copy.deepcopy(default[attr])
        else:
            spec.pop(attr, None)


def _load_copy_of_existing_user(
    ldap_user_name: LdapUsername,
    users: Users,
    ldap_user_connector: LDAPUserConnector,
) -> tuple[UserId, UserSpec] | None:
    """Return the matching user_id and a copy of the user spec if any of the
    following applies, else ``None``:

    1. This LDAP connector already owns the bare ``UserId``.
    2. This LDAP connector already owns the suffixed ``UserId``.
    3. CMK-33824 takeover: a SAML connector currently owns the bare
       ``UserId``. The returned copy has ``connector`` flipped to this LDAP
       connector's id; the caller writes it back via the normal sync plugins
       and the standard modify event is emitted by
       ``_sync_plugins_existing_user``.

    Existing users are never renamed (see ``ldap_suffix_flow.md``); takeover
    therefore matches the bare ``UserId`` only.
    """

    bare = UserId(ldap_user_name)
    if (existing := users.get(bare)) is not None:
        connector_id = existing.get("connector")
        if connector_id == ldap_user_connector.id:
            return bare, copy.deepcopy(existing)

    if ldap_user_connector.has_suffix():
        userid_with_suffix = ldap_user_connector.add_suffix(ldap_user_name)
        if (
            userid_with_suffix in users
            and users[userid_with_suffix].get("connector") == ldap_user_connector.id
        ):
            return userid_with_suffix, copy.deepcopy(users[userid_with_suffix])

    # CMK-33824 takeover branch: must run *after* the two "this connector
    # already owns it" branches above so that the existing ownership wins on
    # the rare overlap of bare-SAML + suffixed-LDAP-of-this-connector.
    if existing is not None and _is_saml_connector(existing.get("connector")):
        ldap_user_connector._logger.info(  # noqa: SLF001
            'TAKEOVER "%(user_id)s": connector %(old_connector)s -> %(new_connector)s',
            {
                "user_id": bare,
                "old_connector": existing.get("connector"),
                "new_connector": ldap_user_connector.id,
            },
        )
        taken_over = copy.deepcopy(existing)
        taken_over["connector"] = ldap_user_connector.id
        return bare, taken_over

    return None


def _create_checkmk_user_for_this_ldap_connection(
    new_user_id: UserId,
    existing_users: Users,
    ldap_connector_id: str,
    ldap_connector_customer_id: str | None,
    default_user_profile: UserSpec,
) -> UserSpec:
    if new_user_id in existing_users:
        raise MKUserError(
            None,
            _("The user ID '%(user_id)s' already exists") % {"user_id": new_user_id},
        )
    new_user_spec = new_user_template(ldap_connector_id, default_user_profile)
    customer_api().set_customer_for_user(new_user_spec, ldap_connector_customer_id)
    new_user_spec.setdefault("alias", new_user_id)
    add_internal_attributes(new_user_spec)
    return new_user_spec


def _create_new_user_spec(
    ldap_user_name: LdapUsername,
    users: Users,
    ldap_user_connector: LDAPUserConnector,
    default_user_profile: UserSpec,
) -> tuple[UserId, UserSpec] | None:
    """Will first attempt to create a new user spec using the user_id passed in. If this
    user_id is already taken and if a suffix is configured, we then attempt to create a
    new user spec using the user_id + the suffix. If this is also already taken, None
    will be returned."""

    if UserId(ldap_user_name) not in users:
        return UserId(ldap_user_name), _create_checkmk_user_for_this_ldap_connection(
            new_user_id=UserId(ldap_user_name),
            existing_users=users,
            ldap_connector_id=ldap_user_connector.id,
            ldap_connector_customer_id=ldap_user_connector.customer_id,
            default_user_profile=default_user_profile,
        )

    user_id_with_suffix = ldap_user_connector.add_suffix(ldap_user_name)
    if ldap_user_connector.has_suffix() and user_id_with_suffix not in users:
        return (
            user_id_with_suffix,
            _create_checkmk_user_for_this_ldap_connection(
                new_user_id=user_id_with_suffix,
                existing_users=users,
                ldap_connector_id=ldap_user_connector.id,
                ldap_connector_customer_id=ldap_user_connector.customer_id,
                default_user_profile=default_user_profile,
            ),
        )

    return None


def _identify_user_modifications(
    checkmk_user_id: UserId,
    existing_user: UserSpec,
    modified_user: UserSpec,
    sync_user_result: SyncUsersResult,
) -> list[str]:
    modified_user_keys = set(modified_user.keys())
    existing_user_keys = set(existing_user.keys())
    common_keys = modified_user_keys.intersection(existing_user_keys)

    modifications: list[str] = []
    pw_changed, edited = False, False
    for key in {k for k in common_keys if k != "notification_rules"}:
        value = existing_user.get(key)
        new_value = modified_user.get(key)
        if isinstance(value, list) and isinstance(new_value, list):
            is_changed = Counter(value) != Counter(new_value)
        else:
            is_changed = value != new_value

        if is_changed:
            if key in {"ldap_pw_last_changed", "serial"}:
                pw_changed = True
            else:
                modifications.append(
                    _("Changed %(key)s from %(old_value)s to %(new_value)s")
                    % {"key": key, "old_value": value, "new_value": new_value}
                )
                edited = True

    if pw_changed:
        sync_user_result.has_changed_passwords = True
        if not edited and has_distributed_setup_remote_sites(active_config.sites):
            sync_user_result.profiles_to_synchronize[checkmk_user_id] = modified_user

    if added := modified_user_keys - common_keys:
        modifications.append(_("Added: %(added)s") % {"added": ", ".join(added)})
    if removed := existing_user_keys - common_keys:
        modifications.append(_("Removed: %(removed)s") % {"removed": ", ".join(removed)})

    return modifications


def _sync_plugins_existing_user(
    checkmk_user_id: UserId,
    ldap_user_spec: LDAPUserSpec,
    checkmk_user_copy: UserSpec,
    users: Users,
    sync_user_result: SyncUsersResult,
    ldap_user_connector: LDAPUserConnector,
    user_attributes: Sequence[tuple[str, UserAttribute]],
) -> None:
    # Reactivate first: the plug-ins then see the unlocked user and, if the account
    # is disabled in the directory, lock it again right away with the AD marker set.
    reactivated = _reactivate_quarantined_user(
        checkmk_user_id, checkmk_user_copy, ldap_user_connector, sync_user_result
    )

    ldap_user_connector.execute_active_sync_plugins(
        checkmk_user_id,
        ldap_user_spec,
        checkmk_user_copy,
        user_attributes,
    )

    if checkmk_user_copy == users[checkmk_user_id]:
        return

    # Always run this for its side effects (password-change tracking, remote-site
    # profile replication), even when the only change is a reactivation.
    modifications = _identify_user_modifications(
        checkmk_user_id=checkmk_user_id,
        existing_user=users[checkmk_user_id],
        modified_user=checkmk_user_copy,
        sync_user_result=sync_user_result,
    )

    if reactivated:
        # The reactivation change/event was already recorded; avoid a redundant
        # "Modified user" entry for the lock/quarantine clearing it implies.
        users[checkmk_user_id] = checkmk_user_copy
        return

    if modifications:
        sync_user_result.changes.append(
            _("LDAP [%(connection_id)s]: Modified user %(user_id)s (%(modifications)s)")
            % {
                "connection_id": ldap_user_connector.id,
                "user_id": checkmk_user_id,
                "modifications": ", ".join(modifications),
            }
        )
        sync_user_result.security_events.append(
            UserManagementEvent(
                event="user modified",
                affected_user=checkmk_user_id,
                acting_user=logged_in_user_id(),
                connector=ConnectorType.LDAP,
                connection_id=ldap_user_connector.id,
            )
        )

        users[checkmk_user_id] = checkmk_user_copy


def _reactivate_quarantined_user(
    checkmk_user_id: UserId,
    checkmk_user_copy: UserSpec,
    ldap_user_connector: LDAPUserConnector,
    sync_user_result: SyncUsersResult,
) -> bool:
    """A previously quarantined user reappeared in LDAP: unlock and clear quarantine.

    Only clears ``locked`` when our own ``ldap_quarantine`` marker is present and the
    user was not already locked when the quarantine started, so a lock set manually
    by an administrator for other reasons is never lifted here (CMK-40515).
    """
    if (quarantine := checkmk_user_copy.get("ldap_quarantine")) is None:
        return False

    del checkmk_user_copy["ldap_quarantine"]
    if not quarantine.get("locked_before_quarantine", False):
        checkmk_user_copy["locked"] = False
    sync_user_result.changes.append(
        _("LDAP [%(connection_id)s]: Reactivated quarantined user %(user_id)s")
        % {"connection_id": ldap_user_connector.id, "user_id": checkmk_user_id}
    )
    sync_user_result.security_events.append(
        UserManagementEvent(
            event="user reactivated",
            affected_user=checkmk_user_id,
            acting_user=logged_in_user_id(),
            connector=ConnectorType.LDAP,
            connection_id=ldap_user_connector.id,
        )
    )
    return True


def _sync_plugins_new_user(
    checkmk_user_id: UserId,
    ldap_user_spec: LDAPUserSpec,
    new_checkmk_user: UserSpec,
    users: Users,
    sync_user_result: SyncUsersResult,
    ldap_user_connector: LDAPUserConnector,
    user_attributes: Sequence[tuple[str, UserAttribute]],
) -> None:
    ldap_user_connector.execute_active_sync_plugins(
        checkmk_user_id,
        ldap_user_spec,
        new_checkmk_user,
        user_attributes,
    )

    users[checkmk_user_id] = new_checkmk_user

    sync_user_result.changes.append(
        _("LDAP [%(connection_id)s]: Created user %(user_id)s")
        % {"connection_id": ldap_user_connector.id, "user_id": checkmk_user_id}
    )
    sync_user_result.security_events.append(
        UserManagementEvent(
            event="user created",
            affected_user=checkmk_user_id,
            acting_user=logged_in_user_id(),
            connector=ConnectorType.LDAP,
            connection_id=ldap_user_connector.id,
        )
    )


def _sync_ldap_user(
    fetched_ldap_user: FetchedLDAPUser,
    users: Users,
    ldap_user_connector: LDAPUserConnector,
    sync_users_result: SyncUsersResult,
    user_attributes: Sequence[tuple[str, UserAttribute]],
    default_user_profile: UserSpec,
    login_attempt: bool = False,
) -> UserId | None:
    """Will attempt to find a user spec for the given ldap_user_name. If it doesn't exist, it
    will attempt to create a new one. If it can't find or create a user spec, we just log a
    'skip sync' message"""
    if (
        userid_and_user := _load_copy_of_existing_user(
            ldap_user_name=fetched_ldap_user.ldap_user_name,
            users=users,
            ldap_user_connector=ldap_user_connector,
        )
    ) is not None:
        existing_user_id, copied_user_spec = userid_and_user
        # CMK-33824 takeover: `_load_copy_of_existing_user` flips the `connector`
        # field on the returned copy when taking a SAML-owned user over. Record
        # an explicit change-log entry so admins can see the ownership transfer,
        # and drop the attributes the previous (SAML) connection managed so its
        # values do not linger when the LDAP connection does not re-provide them.
        # The standard "user modified" security event is then emitted by
        # `_sync_plugins_existing_user`.
        previous_connector = users[existing_user_id].get("connector")
        if previous_connector is not None and previous_connector != copied_user_spec.get(
            "connector"
        ):
            sync_users_result.changes.append(
                _(
                    "LDAP [%(connection_id)s]: Took over user %(user_id)s (was owned by %(previous_connector)s)"
                )
                % {
                    "connection_id": ldap_user_connector.id,
                    "user_id": existing_user_id,
                    "previous_connector": previous_connector,
                }
            )
            _reset_attributes_managed_by_connection(
                user_spec=copied_user_spec,
                managing_connector_id=previous_connector,
                user_attributes=user_attributes,
                default_user_profile=default_user_profile,
            )
        _sync_plugins_existing_user(
            checkmk_user_id=existing_user_id,
            ldap_user_spec=fetched_ldap_user.ldap_user_spec,
            checkmk_user_copy=copied_user_spec,
            users=users,
            sync_user_result=sync_users_result,
            ldap_user_connector=ldap_user_connector,
            user_attributes=user_attributes,
        )
        return existing_user_id

    if ldap_user_connector.create_users_only_on_login() and not login_attempt:
        ldap_user_connector._logger.info(  # noqa: SLF001
            '  SKIP SYNC "%(ldap_user_name)s" (Only create user of "%(connector_id)s" connector on login)',
            {
                "ldap_user_name": fetched_ldap_user.ldap_user_name,
                "connector_id": ldap_user_connector.id,
            },
        )
        return None

    if not login_attempt and not ldap_user_connector.is_authentication_connection():
        ldap_user_connector._logger.info(  # noqa: SLF001
            '  SKIP SYNC "%(ldap_user_name)s" (connector "%(connector_id)s" only syncs attributes; '
            "user creation is reserved for authentication_connections)",
            {
                "ldap_user_name": fetched_ldap_user.ldap_user_name,
                "connector_id": ldap_user_connector.id,
            },
        )
        return None

    if (
        userid_and_new_user := _create_new_user_spec(
            ldap_user_name=fetched_ldap_user.ldap_user_name,
            users=users,
            ldap_user_connector=ldap_user_connector,
            default_user_profile=default_user_profile,
        )
    ) is not None:
        new_user_id, new_user_spec = userid_and_new_user
        _sync_plugins_new_user(
            checkmk_user_id=new_user_id,
            ldap_user_spec=fetched_ldap_user.ldap_user_spec,
            new_checkmk_user=new_user_spec,
            users=users,
            sync_user_result=sync_users_result,
            ldap_user_connector=ldap_user_connector,
            user_attributes=user_attributes,
        )
        return new_user_id

    cant_sync_msg = (
        f'  SKIP SYNC "{fetched_ldap_user.ldap_user_name}" name conflict with user from '
        f'"{ldap_user_connector.id}" connector.'
    )
    if not ldap_user_connector.has_suffix():
        cant_sync_msg += " A suffix should be added to this connector."
    ldap_user_connector._logger.info(cant_sync_msg)  # noqa: SLF001
    return None


@dataclass
class FetchedLDAPUser:
    dn: str
    ldap_user_name: LdapUsername
    ldap_user_spec: LDAPUserSpec


class LDAPUserConnector(UserConnector[LDAPUserConnectionConfig]):
    # TODO: Move this to another place. We should have some managing object for this
    # stores the ldap connection suffixes of all connections
    connection_suffixes: dict[str, str] = {}

    def __init__(self, cfg: LDAPUserConnectionConfig) -> None:
        super().__init__(cfg)

        self._ldap_obj: ldap.ldapobject.ReconnectLDAPObject | None = None
        self._ldap_obj_config: LDAPUserConnectionConfig | None = None
        self._logger = log.logger.getChild("ldap.Connection(%s)" % self.id)

        self._num_queries = 0
        self._user_cache: dict[LdapUsername, FetchedLDAPUser] = {}
        self._group_cache: dict = {}
        self._group_search_cache: dict = {}

        # File for storing the time of the last success event
        self._sync_time_file = cmk.utils.paths.var_dir.joinpath(
            "web/ldap_%s_sync_time.mk" % self.id
        )

        self._save_suffix()

    @classmethod
    @override
    def type(cls) -> ConnectorType:
        return ConnectorType.LDAP

    @classmethod
    @override
    def title(cls) -> str:
        return _("LDAP (Active Directory, OpenLDAP)")

    @classmethod
    @override
    def short_title(cls) -> str:
        return _("LDAP")

    @classmethod
    def get_connection_suffixes(cls) -> dict[str, str]:
        return cls.connection_suffixes

    @property
    @override
    def id(self) -> str:
        return self._config["id"]

    @property
    def customer_id(self) -> None | str:
        if "customer" not in self._config:
            return None
        return self._config["customer"]

    def connect_server(
        self, server: str
    ) -> tuple[ldap.ldapobject.ReconnectLDAPObject, None] | tuple[None, str]:
        """Connects to an LDAP server using the provided server uri"""
        try:
            # We don't want this debugging possibly enabled
            # in production as it leaks sensitive information.
            # if self._logger.isEnabledFor(logging.DEBUG):
            #     os.environ["GNUTLS_DEBUG_LEVEL"] = "99"
            #     ldap.set_option(OPT_DEBUG_LEVEL, 4095)  # type: ignore[attr-defined]
            #     ldap.set_option(ldap.OPT_DEBUG_LEVEL, 4095)
            #     trace_level = 2
            #     trace_file: IO[str] | None = sys.stderr
            # else:
            #     trace_level = 0
            #     trace_file = None

            # Format the LDAP URI and create the connection object
            uri = self._format_ldap_uri(server)
            conn = ldap.ldapobject.ReconnectLDAPObject(
                uri,  # trace_level=trace_level, trace_file=trace_file
            )
            conn.protocol_version = self._config.get("version", 3)
            conn.network_timeout = self._config.get("connect_timeout", 2.0)
            conn.timeout = self._config.get("response_timeout", 5)
            conn.retry_delay = 0.5

            # When using the domain top level as base-dn, the subtree search stumbles with referral objects.
            # whatever. We simply disable them here when using active directory. Hope this fixes all problems.
            if self._is_active_directory():
                conn.set_option(OPT_REFERRALS, 0)

            if "use_ssl" in self._config:
                self._set_tls_options(conn)

            self._default_bind(conn)
            return conn, None

        except (SERVER_DOWN, TIMEOUT, LOCAL_ERROR, LDAPError) as e:
            self._clear_nearest_dc_cache()
            msg = e.message["desc"] if hasattr(e, "message") and "desc" in e.message else "%s" % e

            return None, f"{uri}: {msg}"  # type: ignore[possibly-undefined]

        except MKLDAPException as e:
            self._clear_nearest_dc_cache()
            return None, "%s" % e

    def _format_ldap_uri(self, server: str) -> str:
        uri = "ldaps://" if self.use_ssl() else "ldap://"
        port_spec = ":%d" % self._config["port"] if "port" in self._config else ""
        srv = server[:-1] if server.endswith(".") else server
        return uri + srv + port_spec

    def _set_tls_options(self, conn: ldap.ldapobject.ReconnectLDAPObject) -> None:
        conn.set_option(OPT_X_TLS_CACERTFILE, str(cmk.utils.paths.trusted_ca_file))

        # If libldap is linked to OpenSSL, like on Debian trixie, OpenSSL may try to check CRLs,
        # presumably because the global option TLS_CRLCHECK from `man 5 ldap.conf` option makes it
        # into our context here. Other options, notably including TLS_CACERTDIR, don't make it. The
        # CRL checks cannot be performed and the connection fails.
        # On other systems, linking to GnuTLS, CRL checks were never done.
        #
        # We explicitly disable them for OpenSSL as well.
        #
        # We have to guard this with a try/except as the option doesn't even seem to exist with the
        # GnuTLS backend.
        with contextlib.suppress(ValueError):
            conn.set_option(OPT_X_TLS_CRLCHECK, OPT_X_TLS_CRL_NONE)

        # "Materialize" the settings in libldap.
        # The guard below was apparently needed at least on Ubuntu 17.10 with
        # libldap  2.4.45+dfsg-1ubuntu1 and libgnutls30  3.5.8-6ubuntu3.
        with contextlib.suppress(ValueError):
            conn.set_option(OPT_X_TLS_NEWCTX, 0)

    def connect(self, enforce_new: bool = False, enforce_server: str | None = None) -> None:
        if not enforce_new and self._ldap_obj and self._config == self._ldap_obj_config:
            self._logger.info("LDAP CONNECT - Using existing connecting")
            return  # Use existing connections (if connection settings have not changed)
        self._logger.info("LDAP CONNECT - Connecting...")
        self.disconnect()

        # Some major config var validations

        if not self._config["user_dn"]:
            raise MKLDAPException(
                _(
                    "The distinguished name of the container object, which holds "
                    "the user objects to be authenticated, is not configured. Please "
                    'fix this in the <a href="wato.py?mode=ldap_config">'
                    "LDAP User Settings</a>."
                )
            )

        try:
            errors = []
            servers = [enforce_server] if enforce_server else self.servers()

            for server in servers:
                ldap_obj, error_msg = self.connect_server(server)

                if ldap_obj:
                    self._ldap_obj = ldap_obj
                else:
                    if error_msg is not None:  # it should be, though
                        errors.append(error_msg)
                    continue  # In case of an error, try the (optional) fallback servers

            # Got no connection to any server
            if self._ldap_obj is None:
                raise MKLDAPException(
                    _("LDAP connection failed:\n%(errors)s") % {"errors": "\n".join(errors)}
                )

            # on success, store the connection options the connection has been made with
            self._ldap_obj_config = copy.deepcopy(self._config)

        except Exception:
            # Invalidate connection on failure
            ldap_obj = None
            self.disconnect()
            raise

    def disconnect(self) -> None:
        self._ldap_obj = None
        self._ldap_obj_config = None

    def _discover_nearest_dc(self, domain: str) -> str:
        cached_server = self._get_nearest_dc_from_cache()
        if cached_server:
            self._logger.info("Using cached DC %(cached_server)s", {"cached_server": cached_server})
            return cached_server

        locator = _get_ad_locator()
        locator.m_logger = self._logger
        try:
            server = locator.locate(domain)
            self._cache_nearest_dc(server)
            self._logger.info(
                "  DISCOVERY: Discovered server %(server)r from %(domain)r",
                {"server": server, "domain": domain},
            )
            return server
        except Exception:
            self._logger.info(
                "  DISCOVERY: Failed to discover a server from domain %(domain)r",
                {"domain": domain},
            )
            self._logger.exception("error discovering LDAP server")
            self._logger.info(
                "  DISCOVERY: Try to use domain DNS name %(domain)r as server", {"domain": domain}
            )
            return domain

    def _get_nearest_dc_from_cache(self) -> str | None:
        try:
            return self._nearest_dc_cache_filepath().open(encoding="utf-8").read()
        except OSError:
            pass
        return None

    def _cache_nearest_dc(self, server: str) -> None:
        self._logger.debug("Caching nearest DC %(server)s", {"server": server})
        store.save_text_to_file(self._nearest_dc_cache_filepath(), server)

    def _clear_nearest_dc_cache(self) -> None:
        if not self._uses_discover_nearest_server():
            return

        with contextlib.suppress(OSError):
            self._nearest_dc_cache_filepath().unlink()

    def _nearest_dc_cache_filepath(self) -> Path:
        return self._ldap_caches_filepath() / ("nearest_server.%s" % self.id)

    @classmethod
    def _ldap_caches_filepath(cls) -> Path:
        return cmk.utils.paths.tmp_dir / "ldap_caches"

    @classmethod
    @override
    def config_changed(cls) -> None:
        cls._clear_all_ldap_caches()

    @classmethod
    def _clear_all_ldap_caches(cls) -> None:
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(str(cls._ldap_caches_filepath()))

    # Bind with the default credentials
    def _default_bind(self, conn: ldap.ldapobject.ReconnectLDAPObject | None) -> None:
        try:
            if "bind" in self._config:
                bind_dn, password_id = self._config["bind"]
                self._bind(
                    self._replace_macros(bind_dn),
                    password_id,
                    catch=False,
                    conn=conn,
                )
            else:
                self._bind("", ("password", ""), catch=False, conn=conn)  # anonymous bind
        except INVALID_CREDENTIALS, INAPPROPRIATE_AUTH:
            raise MKLDAPException(
                _(
                    "Unable to connect to LDAP server with the configured bind credentials. "
                    "Please fix this in the "
                    '<a href="wato.py?mode=ldap_config">LDAP connection settings</a>.'
                )
            )

    def _bind(
        self,
        user_dn: str,
        password_id: password_store.PasswordId,
        catch: bool = True,
        conn: ldap.ldapobject.ReconnectLDAPObject | None = None,
    ) -> None:
        if conn is None:
            assert self._ldap_obj is not None
            conn = self._ldap_obj
        self._logger.info("LDAP_BIND %(user_dn)s", {"user_dn": user_dn})
        try:
            conn.simple_bind_s(user_dn, password_store.extract(password_id))
            self._logger.info("  SUCCESS")
        except INVALID_CREDENTIALS, INAPPROPRIATE_AUTH:
            raise
        except LDAPError as e:
            self._logger.info(
                "  FAILED (%(error_class)s: %(error)s)",
                {"error_class": e.__class__.__name__, "error": e},
            )
            if catch:
                raise MKLDAPException(
                    _("Unable to authenticate with LDAP (%(error)s)") % {"error": e}
                )
            raise

    def servers(self) -> list[str]:
        connect_params = self._get_connect_params()
        if self._uses_discover_nearest_server():
            connect_params = cast(Discover, connect_params)
            servers = [self._discover_nearest_dc(connect_params["domain"])]
        else:
            connect_params = cast(Fixed, connect_params)
            servers = [connect_params["server"]] + connect_params.get("failover_servers", [])

        return servers

    def _uses_discover_nearest_server(self) -> bool:
        # 'directory_type': ('ad', {'connect_to': ('discover', {'domain': 'corp.de'})}),
        return self._config["directory_type"][1]["connect_to"][0] == "discover"

    def _get_connect_params(self) -> Fixed | Discover:
        # 'directory_type': ('ad', {'connect_to': ('discover', {'domain': 'corp.de'})}),
        return self._config["directory_type"][1]["connect_to"][1]

    def use_ssl(self) -> bool:
        return "use_ssl" in self._config

    def active_plugins(self) -> ActivePlugins:
        return self._config["active_plugins"]

    def _active_sync_plugins(
        self, user_attributes: Sequence[tuple[str, UserAttribute]]
    ) -> Iterator[tuple[str, dict[str, Any], LDAPAttributePlugin]]:
        plugins = dict(all_attribute_plugins(user_attributes))
        for key, params in self.active_plugins().items():
            try:
                plugin = plugins[key]
            except KeyError:
                continue
            if not params:
                params = {}
            if not isinstance(params, dict):
                raise TypeError(
                    _(
                        'The configuration of the LDAP attribute plug-in "%(key)s" is invalid. '
                        "Please check the configuration."
                    )
                    % {"key": key}
                )
            yield key, params, plugin

    def _directory_type(self) -> str:
        return self._config["directory_type"][0]

    def _is_active_directory(self) -> bool:
        return self._directory_type() == "ad"

    def has_user_base_dn_configured(self) -> bool:
        return self._config["user_dn"] != ""

    def create_users_only_on_login(self) -> bool:
        return self._config.get("create_only_on_login", False)

    def _user_id_attr(self) -> str:
        return self._config.get("user_id", self._ldap_attr("user_id")).lower()

    def _member_attr(self) -> str:
        return self._config.get("group_member", self._ldap_attr("member")).lower()

    def has_bind_credentials_configured(self) -> bool:
        return self._config.get("bind", ("", ""))[0] != ""

    def has_group_base_dn_configured(self) -> bool:
        return self._config["group_dn"] != ""

    def get_group_dn(self) -> DistinguishedName:
        return self._replace_macros(self._config["group_dn"])

    def _get_user_dn(self) -> DistinguishedName:
        return self._replace_macros(self._config["user_dn"])

    def _get_suffix(self) -> str | None:
        return self._config.get("suffix")

    def has_suffix(self) -> bool:
        return self._config.get("suffix") is not None

    def _save_suffix(self) -> None:
        suffix = self._get_suffix()
        if suffix:
            if (
                suffix in LDAPUserConnector.connection_suffixes
                and LDAPUserConnector.connection_suffixes[suffix] != self.id
            ):
                raise MKUserError(
                    None,
                    _(
                        "Found duplicate LDAP connection suffix. "
                        "The LDAP connections %(existing_connection)s and %(connection)s both use "
                        "the suffix %(suffix)s which is not allowed."
                    )
                    % {
                        "existing_connection": LDAPUserConnector.connection_suffixes[suffix],
                        "connection": self.id,
                        "suffix": suffix,
                    },
                )
            LDAPUserConnector.connection_suffixes[suffix] = self.id

    def _needed_attributes(self, user_attributes: Sequence[tuple[str, UserAttribute]]) -> list[str]:
        """Returns a list of all needed LDAP attributes of all enabled plugins"""
        attrs: set[str] = set()
        for _key, params, plugin in self._active_sync_plugins(user_attributes):
            attrs.update(plugin.needed_attributes(self, params))
        return list(attrs)

    def _object_exists(self, dn: DistinguishedName) -> bool:
        try:
            return bool(self._ldap_search(dn, columns=["dn"], scope="base"))
        except Exception:
            return False

    def user_base_dn_exists(self) -> bool:
        return self._object_exists(self._get_user_dn())

    def group_base_dn_exists(self) -> bool:
        return self._object_exists(self.get_group_dn())

    def _ldap_paged_async_search(
        self,
        base: DistinguishedName,
        scope: int,
        filt: str,
        columns: Sequence[str],
    ) -> list[tuple[str, dict[str, list[bytes]]]]:
        self._logger.info("  PAGED ASYNC SEARCH")
        page_size = self._config.get("page_size", 1000)

        lc = SimplePagedResultsControl(size=page_size, cookie="")

        results = []
        while True:
            # issue the ldap search command (async)
            assert self._ldap_obj is not None
            msgid = self._ldap_obj.search_ext(
                _escape_dn(base), scope, filt, columns, serverctrls=[lc]
            )
            unused_code, response, unused_msgid, serverctrls = self._ldap_obj.result3(
                msgid=msgid, timeout=self._config.get("response_timeout", 5)
            )

            for result in response:
                results.append(result)

            # Mark current position in pagination control for next loop
            cookie = None
            for serverctrl in serverctrls:
                if serverctrl.controlType == CONTROL_PAGEDRESULTS:
                    cookie = serverctrl.cookie
                    if cookie:
                        lc.cookie = cookie
                    break
            if not cookie:
                break
        return results

    def _ldap_search(
        self,
        base: DistinguishedName,
        filt: str = "(objectclass=*)",
        columns: Sequence[str] | None = None,
        scope: str = "sub",
        implicit_connect: bool = True,
    ) -> list[tuple[str, dict[str, list[str]]]]:
        if columns is None:
            columns = []

        self._logger.info(
            'LDAP_SEARCH "%(base)s" "%(scope)s" "%(filter)s" "%(columns)r"',
            {"base": base, "scope": scope, "filter": filt, "columns": columns},
        )
        self._num_queries += 1
        start_time = time.time()

        # In some environments, the connection to the LDAP server does not seem to
        # be as stable as it is needed. So we try to repeat the query for three times.
        # -> Don't retry when implicit connect is disabled
        tries_left = 2
        success = False
        last_exc = None

        result: list[tuple[str, dict[str, list[str]]]] = []
        while not success:
            tries_left -= 1
            try:
                if implicit_connect:
                    self.connect()

                result.clear()
                try:
                    for dn, obj in self._ldap_paged_async_search(
                        base, self._ldap_get_scope(scope), filt, columns
                    ):
                        if dn is None:
                            continue  # type: ignore[unreachable]  # skip unwanted answers
                        new_obj = {}
                        for key, val in obj.items():
                            new_obj[key.lower()] = [v.decode("utf-8") for v in val]
                        result.append((dn.lower(), new_obj))
                    success = True
                except NO_SUCH_OBJECT as e:
                    raise MKLDAPException(
                        _('The given base object "%(base)s" does not exist in LDAP (%(error)s))')
                        % {"base": base, "error": e}
                    )

                except FILTER_ERROR as e:
                    raise MKLDAPException(
                        _('The given ldap filter "%(filter)s" is invalid (%(error)s)')
                        % {"filter": filt, "error": e}
                    )

                except SIZELIMIT_EXCEEDED:
                    raise MKLDAPException(
                        _(
                            "The response reached a size limit. This could be due to "
                            "a sizelimit configuration on the LDAP server.<br />Throwing away the "
                            "incomplete results. You should change the scope of operation "
                            "within the ldap or adapt the limit settings of the LDAP server."
                        )
                    )
            except (SERVER_DOWN, TIMEOUT, MKLDAPException) as e:
                self._clear_nearest_dc_cache()

                last_exc = e
                if implicit_connect and tries_left:
                    self._logger.info(
                        "  Received %(error)r. Retrying with clean connection...", {"error": e}
                    )
                    self.disconnect()
                    time.sleep(0.5)
                else:
                    self._logger.info("  Giving up.")
                    break

        duration = time.time() - start_time

        if not success:
            self._logger.info("  FAILED")
            if active_config.debug:
                raise MKLDAPException(
                    _(
                        "Unable to successfully perform the LDAP search (base: %(base)s, scope: %(scope)s, filter: %(filter)s, columns: %(columns)s): %(error)s"
                    )
                    % {
                        "base": escaping.escape_attribute(base),
                        "scope": escaping.escape_attribute(scope),
                        "filter": escaping.escape_attribute(filt),
                        "columns": escaping.escape_attribute(",".join(columns)),
                        "error": last_exc,
                    }
                )
            raise MKLDAPException(
                _("Unable to successfully perform the LDAP search (%(error)s)")
                % {"error": last_exc}
            )

        self._logger.info(
            "  RESULT length: %(result_length)d, duration: %(duration)0.3f",
            {"result_length": len(result), "duration": duration},
        )
        return result

    def _ldap_get_scope(self, scope: str) -> int:
        # Had "subtree" in Checkmk for several weeks. Better be compatible to both definitions.
        if scope in ["sub", "subtree"]:
            return SCOPE_SUBTREE
        if scope == "base":
            return SCOPE_BASE
        if scope == "one":
            return SCOPE_ONELEVEL
        raise Exception("Invalid scope specified: %s" % scope)

    # Returns the ldap filter depending on the configured ldap directory type
    def _ldap_filter(self, key: str, handle_config: bool = True) -> str:
        value = ldap_filter_map[self._directory_type()].get(key, "(objectclass=*)")
        if handle_config:
            if key == "users":
                value = self._config.get("user_filter", value)
            elif key == "groups":
                value = self._config.get("group_filter", value)
        return self._replace_macros(value)

    # Returns the ldap attribute name depending on the configured ldap directory type
    # If a key is not present in the map, the assumption is, that the key matches 1:1
    # Always use lower case here, just to prevent confusions.
    def _ldap_attr(self, key: str) -> str:
        return ldap_attr_map[self._directory_type()].get(key, key).lower()

    # Returns the given distinguished name template with replaced vars
    def _replace_macros(self, tmpl: str) -> str:
        return replace_macros_in_str(tmpl, {"$OMD_SITE$": omd_site() or ""})

    def _sanitize_user_id(self, user_id: str) -> UserId:
        if self._config.get("lower_user_ids", False):
            user_id = user_id.lower()

        umlauts = self._config.get("user_id_umlauts", "keep")

        # Be compatible to old user_id umlaut replacement. These days user_ids support special
        # characters, so the replacement would not be needed anymore. But we keep this for
        # compatibility reasons. FIXME TODO Remove this one day.
        if umlauts == "replace":
            user_id = user_id.translate(
                {
                    ord("ü"): "ue",
                    ord("ö"): "oe",
                    ord("ä"): "ae",
                    ord("ß"): "ss",
                    ord("Ü"): "UE",
                    ord("Ö"): "OE",
                    ord("Ä"): "AE",
                    ord("å"): "aa",
                    ord("Å"): "Aa",
                    ord("Ø"): "Oe",
                    ord("ø"): "oe",
                    ord("Æ"): "Ae",
                    ord("æ"): "ae",
                }
            )

        return UserId(user_id)

    def _get_user(
        self,
        username: LdapUsername,
        no_escape: bool = False,
        additional_columns: list[str] | None = None,
    ) -> FetchedLDAPUser | None:
        """Returns None when the user is not found in the LDAP instance
        or is not uniq, else returns FetchedLDAPUser which includes the
        distinguished name."""

        if username in self._user_cache:
            return self._user_cache[username]

        user_id_attr = self._user_id_attr()

        columns = [user_id_attr]
        if additional_columns:
            columns.extend(additional_columns)

        # Check whether or not the user exists in the directory matching the username AND
        # the user search filter configured in the "LDAP User Settings".
        # It's only ok when exactly one entry is found. Returns the DN and user_id
        # as tuple in this case.
        result = self._ldap_search(
            self._get_user_dn(),
            "(&(%s=%s)%s)"
            % (
                user_id_attr,
                ldap.filter.escape_filter_chars(username),
                self._config.get("user_filter", ""),
            ),
            columns,
            self._config["user_scope"],
        )

        if not result:
            return None

        dn = result[0][0]
        raw_user_id = result[0][1][user_id_attr][0]

        # Filter out users by the optional filter_group
        filter_group_dn = self._config.get("user_filter_group", None)
        if filter_group_dn:
            member_attr = self._member_attr()
            is_member = False
            for member in self._get_filter_group_members(filter_group_dn):
                if member_attr == "memberuid" and raw_user_id == member or dn == member:
                    is_member = True

            if not is_member:
                return None

        fetched_ldap_user = FetchedLDAPUser(
            dn=dn if no_escape else dn.replace("\\", "\\\\"),
            ldap_user_name=LdapUsername(self._sanitize_user_id(raw_user_id)),
            ldap_user_spec={**result[0][1], "dn": [dn]},
        )

        self._user_cache[username] = fetched_ldap_user
        return fetched_ldap_user

    def get_users(
        self,
        user_attributes: Sequence[tuple[str, UserAttribute]],
        add_filter: str = "",
    ) -> dict[LdapUsername, FetchedLDAPUser]:
        user_id_attr = self._user_id_attr()

        columns = [
            user_id_attr,  # needed in all cases as uniq id
        ] + self._needed_attributes(user_attributes)

        filt = self._ldap_filter("users")

        # Create filter by the optional filter_group
        filter_group_dn = self._config.get("user_filter_group", None)
        if filter_group_dn:
            member_attr = self._member_attr()
            # posixGroup objects use the memberUid attribute to specify the group memberships.
            # This is the username instead of the users DN. So the username needs to be used
            # for filtering here.
            user_cmp_attr = user_id_attr if member_attr == "memberuid" else "distinguishedname"

            member_filter_items = []
            for member in self._get_filter_group_members(filter_group_dn):
                member_filter_items.append(
                    "(%s=%s)"
                    % (
                        user_cmp_attr,
                        ldap.filter.escape_filter_chars(
                            _escape_dn(member) if member_attr == "distinguishedname" else member
                        ),
                    )
                )
            add_filter += "(|%s)" % "".join(member_filter_items)

        if add_filter:
            filt = f"(&{filt}{add_filter})"

        fetched_ldap_users = {}
        for dn, ldap_user in self._ldap_search(
            self._get_user_dn(), filt, columns, self._config["user_scope"]
        ):
            if user_id_attr not in ldap_user:
                raise MKLDAPException(
                    _(
                        'The configured User-ID attribute "%(user_id_attr)s" does not exist for the user "%(dn)s"'
                    )
                    % {"user_id_attr": user_id_attr, "dn": dn}
                )

            try:
                user_id = self._sanitize_user_id(ldap_user[user_id_attr][0])
            except ValueError as e:
                self._logger.warning("  SKIP SYNC %(error)s", {"error": e})
                continue

            if user_id:
                ldap_user["dn"] = [dn]
                fetched_ldap_users[LdapUsername(user_id)] = FetchedLDAPUser(
                    dn=dn,
                    ldap_user_name=LdapUsername(user_id),
                    ldap_user_spec=ldap_user,
                )

        return fetched_ldap_users

    def get_groups(self, specific_dn: DistinguishedName | None = None) -> SearchResult:
        filt = self._ldap_filter("groups")
        dn = self.get_group_dn()

        if specific_dn:
            # When using AD, the groups can be filtered by the DN attribute. With
            # e.g. OpenLDAP this is not possible. In that case, change the DN.
            if self._is_active_directory():
                filt = f"(&{filt}(distinguishedName={ldap.filter.escape_filter_chars(_escape_dn(specific_dn))}))"
            else:
                dn = specific_dn

        return self._ldap_search(dn, filt, ["cn"], self._config["group_scope"])

    # TODO: Use get_group_memberships()?
    def _get_filter_group_members(self, filter_group_dn: DistinguishedName) -> list[str]:
        member_attr = self._member_attr()

        try:
            group = self._ldap_search(
                self._replace_macros(filter_group_dn),
                columns=[member_attr],
                scope="base",
            )
        except MKLDAPException:
            group = None

        if not group:
            raise MKLDAPException(
                _(
                    "The configured LDAP user filter group could not be found. "
                    'Please check <a href="%(url)s">your configuration</a>.'
                )
                % {"url": "wato.py?mode=ldap_config&varname=ldap_userspec"}
            )

        return [m.lower() for m in list(group[0][1].values())[0]]

    def _get_group_memberships(
        self, filters: Sequence[str], filt_attr: str = "cn", nested: bool = False
    ) -> GroupMemberships:
        cache_key = (tuple(filters), nested, filt_attr)
        if cache_key in self._group_search_cache:
            return self._group_search_cache[cache_key]

        self._group_cache.setdefault(nested, {})

        if not nested:
            groups = self._get_direct_group_memberships(filters, filt_attr)
        else:
            groups = self._get_nested_group_memberships(filters, filt_attr)

        self._group_search_cache[cache_key] = groups
        return groups

    # When not searching for nested memberships, it is easy when using the an AD base LDAP.
    # The group objects can be queried using the attribute distinguishedname. Therefor we
    # create an alternating match filter to match that attribute when searching by DNs.
    # In OpenLDAP the distinguishedname is no user attribute, therefor it can not be used
    # as filter expression. We have to do one ldap query per group. Maybe, in the future,
    # we change the role sync plug-in parameters to snap-ins to make this part a little easier.
    def _get_direct_group_memberships(
        self, filters: Sequence[str], filt_attr: str
    ) -> GroupMemberships:
        groups: GroupMemberships = {}
        filt = self._ldap_filter("groups")
        member_attr = self._member_attr()

        if self._is_active_directory() or filt_attr != "distinguishedname":
            if filters:
                add_filt = "(|%s)" % "".join(
                    [
                        "(%s=%s)"
                        % (
                            filt_attr,
                            ldap.filter.escape_filter_chars(
                                _escape_dn(f) if filt_attr == "distinguishedname" else f
                            ),
                        )
                        for f in filters
                    ]
                )
                filt = f"(&{filt}{add_filt})"

            for dn, obj in self._ldap_search(
                self.get_group_dn(),
                filt,
                ["cn", member_attr],
                self._config["group_scope"],
            ):
                groups[_unescape_dn(dn)] = {
                    "cn": obj["cn"][0],
                    "members": sorted([m.lower() for m in obj.get(member_attr, [])]),
                }
        else:
            # Special handling for OpenLDAP when searching for groups by DN
            for f_dn in filters:
                # Try to get members from group cache
                try:
                    groups[f_dn] = self._group_cache[False][f_dn]
                    continue
                except KeyError:
                    pass

                for dn, obj in self._ldap_search(
                    self._replace_macros(f_dn), filt, ["cn", member_attr], "base"
                ):
                    groups[f_dn] = {
                        "cn": obj["cn"][0],
                        "members": sorted([m.lower() for m in obj.get(member_attr, [])]),
                    }

        self._group_cache[False].update(groups)

        return groups

    # Nested querying is more complicated. We have no option to simply do a query for group objects
    # to make them resolve the memberships here. So we need to query all users with the nested
    # memberof filter to get all group memberships of that group. We need one query for each group.
    def _get_nested_group_memberships(
        self,
        filters: Sequence[str],
        filt_attr: str,
    ) -> GroupMemberships:
        groups: GroupMemberships = {}

        # Search group members in common ancestor of group and user base DN to be able to use a single
        # query instead of one for groups and one for users below when searching for the members.
        base_dn = self._group_and_user_base_dn()

        for filter_val in filters:
            matched_groups: dict[str, str | None] = {}

            # The memberof query below is only possible when knowing the DN of groups. We need
            # to look for the DN when the caller gives us CNs (e.g. when using the the groups
            # to contact groups plugin).
            if filt_attr == "cn":
                result = self._ldap_search(
                    self.get_group_dn(),
                    f"(&{self._ldap_filter('groups')}(cn={ldap.filter.escape_filter_chars(filter_val)}))",
                    ["dn", "cn"],
                    self._config["group_scope"],
                )
                if not result:
                    continue  # Skip groups which can not be found

                for dn, attrs in result:
                    matched_groups[dn] = attrs["cn"][0]
            else:
                # in case of asking with DNs in nested mode, the resulting objects have the
                # cn set to None for all objects. We do not need it in that case.
                dn = filter_val
                matched_groups[dn] = None

            # Now lookup the memberships. Previously we used the filter "memberOf:1.2.840.113556.1.4.1941:"
            # here which seemed to be a performance problem. Resolving the nesting involves more single
            # queries but performs much better.
            for dn, cn in matched_groups.items():
                # Avoid double escaping:
                # self._ldap_search escapes the 'dn' but here we've got already escaped 'dn', ie.
                # >>> s = u'cn=#my cn,ou=my_groups,ou=my_u,dc=my_dc,dc=my_dc'
                # >>> s = s.replace("#", r"\#")
                # u'cn=\\#my cn,ou=my_groups,ou=my_u,dc=my_dc,dc=my_dc'
                # >>> s = s.replace("#", r"\#")
                # u'cn=\\\\#my cn,ou=my_groups,ou=my_u,dc=my_dc,dc=my_dc'
                # => Results in 'No such object'
                dn = _unescape_dn(dn)

                # Try to get members from group cache
                try:
                    groups[dn] = self._group_cache[True][dn]
                    continue
                except KeyError:
                    pass

                # In case we don't have the cn we need to fetch it. It may be needed, e.g. by the contact group
                # sync plugin
                if cn is None:
                    group = self._ldap_search(
                        dn, filt="(objectclass=group)", columns=["cn"], scope="base"
                    )
                    if group:
                        cn = group[0][1]["cn"][0]
                assert cn is not None

                filt = "(memberof=%s)" % ldap.filter.escape_filter_chars(_escape_dn(dn))
                groups[dn] = {
                    "members": [],
                    "cn": cn,
                }

                members = groups[dn]["members"]
                assert isinstance(members, list)

                # Register the group construct, collect the members later. This way we can also
                # catch the case where a group refers to itself, which is prevented by some LDAP
                # editing tools, like "Active Directory Users & Computers", but can somehow be
                # configured, e.g. when configuring universal distribution lists using ADSIEdit
                # it was possible to configure something like this at least in older directories.
                self._group_cache[True][dn] = groups[dn]

                sub_group_filters = []
                for obj_dn, obj in self._ldap_search(base_dn, filt, ["dn", "objectclass"], "sub"):
                    if "user" in obj["objectclass"]:
                        members.append(obj_dn)

                    elif "group" in obj["objectclass"]:
                        sub_group_filters.append(obj_dn)

                # TODO: This could be optimized by first collecting all sub groups of all searched
                # groups, then collecting them all together
                for _sub_group_dn, sub_group in self._get_group_memberships(
                    sub_group_filters, filt_attr="dn", nested=True
                ).items():
                    members += sub_group["members"]

                members.sort()

        return groups

    def _group_and_user_base_dn(self) -> str:
        user_dn = ldap.dn.str2dn(self._get_user_dn())
        group_dn = ldap.dn.str2dn(self.get_group_dn())

        common_len = min(len(user_dn), len(group_dn))
        user_dn, group_dn = user_dn[-common_len:], group_dn[-common_len:]

        base_dn = None
        for i in range(common_len):
            if user_dn[i:] == group_dn[i:]:
                base_dn = user_dn[i:]
                break

        if base_dn is None:
            raise MKLDAPException(
                _(
                    "Unable to synchronize nested groups (found no common base DN for user base "
                    'DN "%(user_dn)s" and group base DN "%(group_dn)s")'
                )
                % {"user_dn": self._get_user_dn(), "group_dn": self.get_group_dn()}
            )

        return ldap.dn.dn2str(base_dn)

    #
    # USERDB API METHODS
    #

    @override
    def check_credentials(
        self,
        user_id: UserId,
        password: Password,
        user_attributes: Sequence[tuple[str, UserAttribute]],
        user_connections: Sequence[UserConnectionConfig],
        default_user_profile: UserSpec,
    ) -> CheckCredentialsResult:
        """This function only validates credentials, no locked checking or similar"""
        if not self.is_authentication_connection():
            # The site does not list this connection in its
            # authentication_connections: it must not log anybody in here, no
            # matter whether the user exists in the directory.
            self._logger.info(
                '  SKIP LOGIN connector "%(connector_id)s" is not enabled for '
                "authentication on this site",
                {"connector_id": self.id},
            )
            return None

        # Suffix based connection enforcement only applies to users that are
        # not yet assigned to a connection
        user_connection_id = self._connection_id_of_user(user_id)

        try:
            self.connect()
        except Exception:
            self._logger.exception("Failed to connect to LDAP:")
            # Could not connect to any of the LDAP servers, or unknown error. Skip this connection.
            return None

        enforce_this_connection = None
        # Also honor users that are currently not known, e.g. when sync did not
        # already happened
        if user_connection_id is None:
            # Did the user provide an suffix with his user_id? This might enforce
            # LDAP connections to be choosen or skipped.
            # self._user_enforces_this_connection can return either:
            #   True:  This connection is enforced
            #   False: Another connection is enforced
            #   None:  No connection is enforced
            enforce_this_connection = self._user_enforces_this_connection(user_id)
            if enforce_this_connection is False:
                return None  # Skip this connection, another one is enforced

        if (
            fetched_ldap_user := self._get_user(
                self._strip_suffix(user_id),
                no_escape=True,
                additional_columns=self._needed_attributes(user_attributes),
            )
        ) is None:  # The user does not exist on the LDAP server
            if enforce_this_connection:
                return CredentialFailure.UNKNOWN_USER  # Refuse login
            return None  # Try next connection (if available)

        if not self._bind_single_ldap_user(
            dn=fetched_ldap_user.dn, password=password, user_id=user_id
        ):
            return CredentialFailure.INVALID_CREDENTIALS

        if (
            synced_user_id := self._sync_and_save_single_ldap_user(
                fetched_ldap_user=fetched_ldap_user,
                user_connections=user_connections,
                user_attributes=user_attributes,
                default_user_profile=default_user_profile,
            )
        ) is None:
            return CredentialFailure.USER_ID_CONFLICT
        return synced_user_id

    def _bind_single_ldap_user(self, dn: str, password: Password, user_id: UserId) -> bool:
        """Try to bind with the user provided credentials. Binds the default
        authentication when done.
        """
        try:
            self._bind(dn, ("password", password.raw))
            result = True
        except (INVALID_CREDENTIALS, INAPPROPRIATE_AUTH) as e:
            self._logger.warning(
                "Unable to authenticate user %(user_id)s. Reason: %(reason)s",
                {"user_id": user_id, "reason": e.args[0].get("desc", e)},
            )
            result = False
        except Exception:
            self._logger.exception(
                "  Exception during authentication (User: %(user_id)s)", {"user_id": user_id}
            )
            result = False

        self._default_bind(self._ldap_obj)
        return result

    def _sync_and_save_single_ldap_user(
        self,
        fetched_ldap_user: FetchedLDAPUser,
        user_connections: Sequence[UserConnectionConfig],
        user_attributes: Sequence[tuple[str, UserAttribute]],
        default_user_profile: UserSpec,
    ) -> UserId | None:
        """Sync the LDAP user with the Checkmk user. Will attempt to create
        the Checkmk user if it does not exist. Saves any changes when done.
        Returns the userid of the sync'd user, or None when sync fails.
        """

        sync_user_result = SyncUsersResult(
            sync_start_time=time.time(),
            fetched_users={fetched_ldap_user.ldap_user_name: fetched_ldap_user},
        )
        users = load_users(lock=True)
        self._logger.info("SYNC STARTED")
        self._num_queries = 0

        userid = _sync_ldap_user(
            fetched_ldap_user=fetched_ldap_user,
            users=users,
            ldap_user_connector=self,
            sync_users_result=sync_user_result,
            user_attributes=user_attributes,
            default_user_profile=default_user_profile,
            login_attempt=True,
        )
        self._complete_sync(
            sync_users_result=sync_user_result,
            only_username=userid,
            users=users,
            user_connections=user_connections,
            save_users_func=save_users,
            user_attributes=user_attributes,
        )
        return userid

    def _connection_id_of_user(self, user_id: UserId) -> str | None:
        if not Path.exists(cmk.utils.paths.profile_dir / user_id):
            return None

        user = load_cached_profile(user_id)
        if user is None:
            return None
        return user.get("connector")

    def _user_enforces_this_connection(self, username: UserId) -> bool | None:
        matched_connection_ids = []
        for (
            suffix,
            connection_id,
        ) in LDAPUserConnector.get_connection_suffixes().items():
            if self._username_matches_suffix(username, suffix):
                matched_connection_ids.append(connection_id)

        if not matched_connection_ids:
            return None
        if len(matched_connection_ids) > 1:
            raise MKUserError(None, _("Unable to match connection"))
        return matched_connection_ids[0] == self.id

    def _username_matches_suffix(self, username: UserId, suffix: str) -> bool:
        return username.endswith("@" + suffix)

    def _strip_suffix(self, username: UserId) -> LdapUsername:
        suffix = self._get_suffix()
        if suffix and self._username_matches_suffix(username, suffix):
            return username[: -(len(suffix) + 1)]
        return username

    def add_suffix(self, username: LdapUsername) -> UserId:
        suffix = self._get_suffix()
        if username.endswith(f"@{suffix}"):
            return UserId(username)
        return UserId(f"{username}@{suffix}")

    def _quarantine_or_remove_users_no_longer_in_ldap(
        self,
        users: Users,
        ldap_users: dict[LdapUsername, FetchedLDAPUser],
        sync_users_result: SyncUsersResult,
    ) -> None:
        retention = active_config.ldap_quarantine_period
        now = int(time.time())
        for user_id, user in list(users.items()):
            if user.get("connector") != self.id or self._strip_suffix(user_id) in ldap_users:
                continue

            if retention is None:
                # Quarantine disabled: keep the historic immediate-deletion behavior.
                self._delete_vanished_ldap_user(users, user_id, sync_users_result)
                continue

            if user.get("ldap_quarantine") is not None:
                # Already quarantined; the cleanup cron job handles expiry.
                continue

            user["ldap_quarantine"] = QuarantineInfo(
                quarantined_on=now,
                connection_id=self.id,
                locked_before_quarantine=bool(user.get("locked", False)),
            )
            user["locked"] = True
            sync_users_result.changes.append(
                _("LDAP [%(connection_id)s]: Quarantined user %(user_id)s")
                % {"connection_id": self.id, "user_id": user_id}
            )
            log_security_event(
                UserManagementEvent(
                    event="user quarantined",
                    affected_user=user_id,
                    acting_user=logged_in_user_id(),
                    connector=self.type(),
                    connection_id=self.id,
                )
            )

    def _delete_vanished_ldap_user(
        self,
        users: Users,
        user_id: UserId,
        sync_users_result: SyncUsersResult,
    ) -> None:
        del users[user_id]  # remove the user
        sync_users_result.deleted_users.append(user_id)
        sync_users_result.changes.append(
            _("LDAP [%(connection_id)s]: Removed user %(user_id)s")
            % {"connection_id": self.id, "user_id": user_id}
        )
        log_security_event(
            UserManagementEvent(
                event="user deleted",
                affected_user=user_id,
                acting_user=logged_in_user_id(),
                connector=self.type(),
                connection_id=self.id,
            )
        )

    @override
    def do_sync(
        self,
        *,
        add_to_changelog: bool,  # unused
        only_username: UserId | None,
        user_attributes: Sequence[tuple[str, UserAttribute]],
        load_users_func: LoadUsersFunction,
        save_users_func: SaveUsersFunction,
        default_user_profile: UserSpec,
    ) -> None:
        if not self.has_user_base_dn_configured():
            self._logger.info('Not trying sync (no "user base DN" configured)')
            return  # silently skip sync without configuration

        self._logger.info("SYNC STARTED")

        if not self.is_sync_connection():
            self._logger.info(
                '  SKIP SYNC connector "%(connector_id)s" is not enabled for attribute '
                "synchronization on this site",
                {"connector_id": self.id},
            )
            return

        self._logger.info(
            "  SYNC PLUGINS: %(plugins)s", {"plugins": ", ".join(self.active_plugins().keys())}
        )

        # Flush ldap related before each sync to have a caching only for the
        # current sync process
        self._flush_caches()

        start_time = time.time()

        fetched_ldap_users = self.get_users(user_attributes)
        users: Users = load_users_func(lock=True)

        sync_users_result = SyncUsersResult(
            sync_start_time=start_time,
            fetched_users=fetched_ldap_users,
        )

        self._quarantine_or_remove_users_no_longer_in_ldap(
            users=users,
            ldap_users=fetched_ldap_users,
            sync_users_result=sync_users_result,
        )

        for fetched_ldap_user in fetched_ldap_users.values():
            _sync_ldap_user(
                fetched_ldap_user=fetched_ldap_user,
                users=users,
                ldap_user_connector=self,
                sync_users_result=sync_users_result,
                user_attributes=user_attributes,
                default_user_profile=default_user_profile,
            )

        self._complete_sync(
            sync_users_result=sync_users_result,
            only_username=only_username,
            users=users,
            user_connections=active_config.user_connections,  # TODO user connections should be independent of active config
            save_users_func=save_users_func,
            user_attributes=user_attributes,
        )

        self._set_last_sync_time()

    def _complete_sync(
        self,
        sync_users_result: SyncUsersResult,
        only_username: UserId | None,
        users: Users,
        user_connections: Sequence[UserConnectionConfig],
        save_users_func: SaveUsersFunction,
        user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> None:
        """Call hook, log changes, save changes, release locks"""
        try:
            hooks.call(
                "ldap-sync-finished",
                self._logger,
                sync_users_result.profiles_to_synchronize,
                sync_users_result.changes,
                active_config.sites,
                active_config.wato_enabled,
                active_config.wato_use_git,
                active_config.debug,
            )
        except AttributeError, AssertionError:
            # This sync also runs while a user is being authenticated, i.e. before flask has
            # opened the session. Hooks that need a user context cannot work that early,
            # see logged_in_user_id(). The users are synced correctly at this point, so
            # don't fail just log.
            self._logger.debug("Skipped the ldap-sync-finished hook", exc_info=True)

        duration = time.time() - sync_users_result.sync_start_time
        self._logger.info(
            "SYNC FINISHED - Duration: %(duration)0.3f sec, Queries: %(num_queries)d",
            {"duration": duration, "num_queries": self._num_queries},
        )

        # TODO: Maybe move this to the ldap-sync-finished hook?
        for security_event in sync_users_result.security_events:
            log_security_event(security_event)

        if sync_users_result.changes or sync_users_result.has_changed_passwords:
            save_users_func(
                users,
                user_attributes,
                user_connections,
                datetime.now(),
                active_config.wato_pprint_config,
                True,
                changed_users=[only_username] if only_username else "all",
            )
            if sync_users_result.deleted_users:
                hooks.call("users-deleted", sync_users_result.deleted_users)
        else:
            release_users_lock()

        self._set_last_sync_time()

    def execute_active_sync_plugins(
        self,
        user_id: UserId,
        ldap_user: LDAPUserSpec,
        user: UserSpec,
        user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> None:
        for _key, params, plugin in self._active_sync_plugins(user_attributes):
            # sync_func doesn't expect UserSpec yet. In fact, it will access some LDAP-specific
            # attributes that aren't defined by UserSpec.
            user.update(plugin.sync_func(self, params, user_id, ldap_user, user, user_attributes))  # type: ignore[typeddict-item]

    def _flush_caches(self) -> None:
        self._num_queries = 0
        self._user_cache.clear()
        self._group_cache.clear()
        self._group_search_cache.clear()

    def _set_last_sync_time(self) -> None:
        with self._sync_time_file.open("w", encoding="utf-8") as f:
            f.write("%s\n" % time.time())

    @override
    def is_enabled(self) -> bool:
        if self._config["disabled"]:
            return False
        return self.is_authentication_connection() or self.is_sync_connection()

    def is_authentication_connection(self) -> bool:
        """True if this LDAP connector is listed for login authentication on the
        current site, i.e. ``authentication_connections`` contains
        ``("ldap", self.id)``.

        Only such connectors verify credentials in ``check_credentials``.
        Connectors that only appear in ``user_attribute_sync_connections`` (and
        not here) update existing users and remove users they own when those
        leave LDAP, but must neither log users in nor create new users during
        the periodic background sync (user creation is reserved for
        authentication connections).
        """
        site_config = active_config.sites[omd_site()]
        return any(
            entry[0] == "ldap" and entry[1] == self.id
            for entry in effective_authentication_connections(site_config)
        )

    def is_sync_connection(self) -> bool:
        """True if this LDAP connector takes part in the periodic user attribute
        synchronization on the current site, i.e. ``user_attribute_sync_connections``
        is ``"all"`` or lists ``self.id``.

        A connector that is only listed in ``authentication_connections`` logs
        users in (and syncs that one user during the login) but is left alone by
        the background job.
        """
        sync_connections = effective_user_attribute_sync_connections()
        if sync_connections == "all":
            return True
        if sync_connections == "disabled":
            return False
        return self.id in sync_connections

    @override
    def sync_is_needed(self) -> bool:
        return (
            self.is_sync_connection()
            and self._get_last_sync_time() + self._get_cache_livetime() <= time.time()
        )

    def _get_last_sync_time(self) -> float:
        try:
            with self._sync_time_file.open(encoding="utf-8") as f:
                return float(f.read().strip())
        except Exception:
            return 0

    def _get_cache_livetime(self) -> int:
        return self._config["cache_livetime"]

    # Calculates the attributes of the users which are locked for users managed
    # by this connector
    @override
    def locked_attributes(
        self, user_attributes: Sequence[tuple[str, UserAttribute]]
    ) -> Sequence[str]:
        locked = {"password"}  # This attributes are locked in all cases!
        for _key, params, plugin in self._active_sync_plugins(user_attributes):
            locked.update(plugin.lock_attributes(params))
        return list(locked)

    # Calculates the attributes added in this connector which shall be written to
    # the multisites users.mk
    @override
    def multisite_attributes(
        self, user_attributes: Sequence[tuple[str, UserAttribute]]
    ) -> list[str]:
        attrs: set[str] = set()
        for _key, _params, plugin in self._active_sync_plugins(user_attributes):
            attrs.update(plugin.multisite_attributes)
        return list(attrs)

    # Calculates the attributes added in this connector which shal NOT be written to
    # the check_mks contacts.mk
    @override
    def non_contact_attributes(
        self, user_attributes: Sequence[tuple[str, UserAttribute]]
    ) -> list[str]:
        attrs: set[str] = set()
        for _key, _params, plugin in self._active_sync_plugins(user_attributes):
            attrs.update(plugin.non_contact_attributes)
        return list(attrs)


def _escape_dn(dn: str) -> str:
    """Handle "#" in DNs (as allowed by Active Directory)

    This is obviously not a full featured escaping function for the DNs. This
    might be ldap.dn.escape_dn_chars for the single component parts of the DN.
    It might also be a good way to use ldap.dn.str2dn/dn2str to really parse
    the DN and ensure it is a valid one. But this is nothing for a small bug
    fix in the current stable.
    """
    return dn.replace("#", r"\#")


def _unescape_dn(dn: str) -> str:
    """Inverse of _escape_dn()"""
    return dn.replace(r"\#", "#")


# .
#   .--Attributes----------------------------------------------------------.
#   |              _   _   _        _ _           _                        |
#   |             / \ | |_| |_ _ __(_) |__  _   _| |_ ___  ___             |
#   |            / _ \| __| __| '__| | '_ \| | | | __/ _ \/ __|            |
#   |           / ___ \ |_| |_| |  | | |_) | |_| | ||  __/\__ \            |
#   |          /_/   \_\__|\__|_|  |_|_.__/ \__,_|\__\___||___/            |
#   |                                                                      |
#   +----------------------------------------------------------------------+
#   | The LDAP User Connector provides some kind of plug-in mechanism to    |
#   | modulize which ldap attributes are synchronized and how they are     |
#   | synchronized into Checkmk. The standard attribute plug-ins           |
#   | are defnied here.                                                    |
#   '----------------------------------------------------------------------'


class LDAPAttributePlugin:
    """Base class for all LDAP attribute synchronization plugins"""

    def __init__(
        self,
        *,
        builtin: bool,
        ident: str,
        title: str,
        help_text: str | HTML | None,
    ) -> None:
        self._builtin = builtin
        self._ident = ident
        self._title = title
        self._help_text = help_text

    @property
    def is_builtin(self) -> bool:
        return self._builtin

    @property
    def ident(self) -> str:
        return self._ident

    @property
    def title(self) -> str:
        return self._title

    @property
    def help(self) -> str | HTML | None:
        return self._help_text

    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        """List of user attributes to lock

        Normally the attributes that are modified by the sync_func()"""
        raise NotImplementedError

    def needed_attributes(
        self,
        _connection: LDAPUserConnector,
        _params: dict[str, Any],
    ) -> list[str]:
        """Gathers the LDAP user attributes that are needed by this plug-in"""
        raise NotImplementedError

    def sync_func(
        self,
        _connection: LDAPUserConnector,
        _params: dict[str, Any],
        _user_id: UserId,
        _ldap_user: LDAPUserSpec,
        _user: UserSpec,
        user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict:
        """Executed during user synchronization to modify the "user" structure"""
        raise NotImplementedError

    def parameters(self, _connection: LDAPUserConnector | None) -> FixedValue | Dictionary:
        return FixedValue(
            title=self.title,
            help=self.help,
            value={},
            totext=_("This synchronization plug-in has no parameters."),
        )

    @property
    def multisite_attributes(self) -> list[str]:
        """When a plug-in introduces new user attributes, it should declare the output target for
        this attribute. It can either be written to the multisites users.mk or the check_mk
        contacts.mk to be forwarded to nagios. Undeclared attributes are stored in the check_mk
        contacts.mk file."""
        return []

    @property
    def non_contact_attributes(self) -> list[str]:
        """When a plug-in introduces new user attributes, it should declare the output target for
        this attribute. It can either be written to the multisites users.mk or the check_mk
        contacts.mk to be forwarded to nagios. Undeclared attributes are stored in the check_mk
        contacts.mk file."""
        return []


class LDAPAttributePluginRegistry(cmk.ccc.plugin_registry.Registry[LDAPAttributePlugin]):
    @override
    def plugin_name(self, instance: LDAPAttributePlugin) -> str:
        return instance.ident


class LDAPUserAttributePlugin(LDAPAttributePlugin):
    """Base class for all custom user attribute based sync plugins"""

    def __init__(self, *, ident: str, title: str, help_text: str | HTML | None) -> None:
        super().__init__(
            builtin=False,
            ident=ident,
            title=title,
            help_text=help_text,
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return [self.ident]

    @override
    def needed_attributes(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
    ) -> list[str]:
        return [params.get("attr", connection._ldap_attr(self.ident)).lower()]  # noqa: SLF001

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        _user_id: UserId,
        ldap_user: LDAPUserSpec,
        user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict:
        attr = self.needed_attributes(connection, params)[0]
        if attr in ldap_user:
            attr_value = ldap_user[attr][0]
            # LDAP attribute in boolean format sends str "TRUE" or "FALSE"
            if self.ident == "disable_notifications":
                return {self.ident: {"disable": True} if attr_value == "TRUE" else {}}
            return {self.ident: attr_value}
        return {}

    @override
    def parameters(self, connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=[
                (
                    "attr",
                    TextInput(
                        title=_("LDAP attribute to sync"),
                        help=_(
                            "The LDAP attribute whose contents shall be synced into this custom attribute."
                        ),
                        default_value=lambda: ldap_attr_of_connection(connection, self.ident),
                    ),
                ),
            ],
        )


ldap_attribute_plugin_registry = LDAPAttributePluginRegistry()


def all_attribute_plugins(
    user_attributes: Sequence[tuple[str, UserAttribute]],
) -> list[tuple[str, LDAPAttributePlugin]]:
    return [
        *ldap_attribute_plugin_registry.items(),
        *_config_based_custom_user_attribute_sync_plugins(user_attributes),
    ]


def ldap_attribute_plugins_elements(
    connection: LDAPUserConnector | None,
    user_attributes: Sequence[tuple[str, UserAttribute]],
) -> list[tuple[str, FixedValue | Dictionary]]:
    """Returns a list of pairs (key, parameters) of all available attribute plugins"""
    return [
        (key, plugin.parameters(connection))
        for key, plugin in sorted(all_attribute_plugins(user_attributes), key=lambda x: x[1].title)
    ]


def _config_based_custom_user_attribute_sync_plugins(
    user_attributes: Sequence[tuple[str, UserAttribute]],
) -> list[tuple[str, LDAPAttributePlugin]]:
    return [
        (
            name,
            LDAPUserAttributePlugin(
                ident=name,
                title=attr.valuespec().title() or name,
                help_text=attr.valuespec().help(),
            ),
        )
        for name, attr in user_attributes
    ]


# Helper function for gathering the default LDAP attribute names of a connection.
def ldap_attr_of_connection(connection: LDAPUserConnector | None, attr: str) -> str:
    if not connection:
        # Handle "new connection" situation where there is no connection object existant yet.
        # The default type is "Active directory", so we use it here.
        return ldap_attr_map["ad"].get(attr, attr).lower()
    return connection._ldap_attr(attr)  # noqa: SLF001


# Helper function for gathering the default LDAP filters of a connection.
def ldap_filter_of_connection(
    connection: LDAPUserConnector | None, key: str, handle_config: bool
) -> str:
    if not connection:
        # Handle "new connection" situation where there is no connection object existent yet.
        # The default type is "Active directory", so we use it here.
        return ldap_filter_map["ad"].get(key, "(objectclass=*)")
    return connection._ldap_filter(key, handle_config)  # noqa: SLF001


def _get_connection_choices(add_this: bool = True) -> list[tuple[str | None, str]]:
    choices: list[tuple[str | None, str]] = []

    if add_this:
        choices.append((None, _("This connection")))

    for connection in get_ldap_connections().values():
        descr = connection["description"]
        if not descr:
            descr = connection["id"]
        choices.append((connection["id"], descr))

    return choices


# This is either the user id or the user distinguished name,
# depending on the LDAP server to communicate with
# OPENLDAP _member_attr() -> memberuid
# AD _member_attr() -> member
def _get_group_member_cmp_val(
    connection: LDAPUserConnector, user_id: UserId, ldap_user: LDAPUserSpec
) -> str:
    return user_id.lower() if connection._member_attr() == "memberuid" else ldap_user["dn"][0]  # noqa: SLF001


def _get_groups_of_user(
    connection: LDAPUserConnector,
    user_id: UserId,
    ldap_user: LDAPUserSpec,
    cg_names: Sequence[str],
    nested: bool,
    other_connection_ids: Sequence[str],
) -> list[str]:
    # Figure out how to check group membership.
    user_cmp_val = _get_group_member_cmp_val(connection, user_id, ldap_user)

    # Get list of LDAP connections to query
    connections = {connection}
    for connection_id in other_connection_ids:
        c = get_connection(connection_id)
        if c:
            assert isinstance(c, LDAPUserConnector)
            connections.add(c)

    dn_names = [n.lower() for n in cg_names if "=" in n]
    cn_names = [n.lower() for n in cg_names if "=" not in n]

    group_ids: list[str] = []

    if dn_names:
        dn_groups: GroupMemberships = {}
        for conn in connections:
            dn_groups.update(
                conn._get_group_memberships(dn_names, filt_attr="distinguishedname", nested=nested)  # noqa: SLF001
            )
        for dn, group in dn_groups.items():
            if user_cmp_val in group["members"]:
                group_ids.append(dn)

    if cn_names:
        cn_groups: GroupMemberships = {}
        for conn in connections:
            cn_groups.update(conn._get_group_memberships(cn_names, nested=nested))  # noqa: SLF001
        for group in cn_groups.values():
            if user_cmp_val in group["members"]:
                assert isinstance(group["cn"], str)
                group_ids.append(group["cn"])

    return group_ids


def _group_membership_parameters() -> list[DictionaryEntry]:
    return [
        (
            "nested",
            FixedValue(
                title=_("Handle nested group memberships (Active Directory only at the moment)"),
                help=_(
                    "Once you enable this option, this plug-in will not only handle direct "
                    "group memberships, instead it will also dig into nested groups and treat "
                    "the members of those groups as contact group members as well. Please bear in mind "
                    "that this feature might increase the execution time of your LDAP sync."
                ),
                value=True,
                totext=_("Nested group memberships are resolved"),
            ),
        ),
        (
            "other_connections",
            ListChoice(
                title=_("Sync group memberships from other connections"),
                help=_(
                    "This is a special feature for environments where user accounts are located "
                    "in one LDAP directory and groups objects having them as members are located "
                    "in other directories. You should only enable this feature when you are in this "
                    "situation and really need it. The current connection is always used."
                ),
                # TODO typing: ListChoice doesn't actually allow None in the choice tuples
                # (aka ListChoiceChoice), yet that's what we get here.
                choices=lambda: _get_connection_choices(add_this=False),  # type: ignore[arg-type]
            ),
        ),
    ]


class LDAPAttributePluginMail(LDAPAttributePlugin):
    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="email",
            title=_("Email address"),
            help_text=_("Synchronizes the email of the LDAP user account into Checkmk."),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return ["email"]

    @override
    def needed_attributes(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
    ) -> list[str]:
        return [params.get("attr", connection._ldap_attr("mail")).lower()]  # noqa: SLF001

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        _user_id: UserId,
        ldap_user: LDAPUserSpec,
        _user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict[str, str]:
        sync_attribute = cast(SyncAttribute, params)
        mail = ""
        mail_attr = sync_attribute.get("attr", connection._ldap_attr("mail")).lower()  # noqa: SLF001
        if ldap_user.get(mail_attr):
            mail = ldap_user[mail_attr][0].lower()

        if mail:
            return {"email": mail}
        return {}

    @override
    def parameters(self, connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=[
                (
                    "attr",
                    TextInput(
                        title=_("LDAP attribute to sync"),
                        help=_("The LDAP attribute containing the mail address of the user."),
                        default_value=lambda: ldap_attr_of_connection(connection, "mail"),
                    ),
                ),
            ],
        )


# .
#   .--Alias---------------------------------------------------------------.
#   |                           _    _ _                                   |
#   |                          / \  | (_) __ _ ___                         |
#   |                         / _ \ | | |/ _` / __|                        |
#   |                        / ___ \| | | (_| \__ \                        |
#   |                       /_/   \_\_|_|\__,_|___/                        |
#   |                                                                      |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginAlias(LDAPAttributePlugin):
    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="alias",
            title=_("Alias"),
            help_text=_(
                "Populates the alias attribute of the Setup user by synchronizing an attribute "
                "from the LDAP user account. By default, the LDAP attribute <tt>cn</tt> is used."
            ),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return ["alias"]

    @override
    def needed_attributes(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
    ) -> list[str]:
        return [params.get("attr", connection._ldap_attr("cn")).lower()]  # noqa: SLF001

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        _user_id: UserId,
        ldap_user: LDAPUserSpec,
        _user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict[str, str]:
        sync_attribute = cast(SyncAttribute, params)
        attr = sync_attribute.get("attr", connection._ldap_attr("cn")).lower()  # noqa: SLF001
        return {self.ident: ldap_user[attr][0]} if attr in ldap_user else {}

    @override
    def parameters(self, connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=[
                (
                    "attr",
                    TextInput(
                        title=_("LDAP attribute to sync"),
                        help=_("The LDAP attribute containing the alias of the user."),
                        default_value=lambda: ldap_attr_of_connection(connection, "cn"),
                    ),
                ),
            ],
        )


# .
#   .--Auth Expire---------------------------------------------------------.
#   |           _         _   _       _____            _                   |
#   |          / \  _   _| |_| |__   | ____|_  ___ __ (_)_ __ ___          |
#   |         / _ \| | | | __| '_ \  |  _| \ \/ / '_ \| | '__/ _ \         |
#   |        / ___ \ |_| | |_| | | | | |___ >  <| |_) | | | |  __/         |
#   |       /_/   \_\__,_|\__|_| |_| |_____/_/\_\ .__/|_|_|  \___|         |
#   |                                           |_|                        |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginAuthExpire(LDAPAttributePlugin):
    """Checks whether or not the user auth must be invalidated

    This is done by increasing the auth serial of the user. In first instance, it must parse
    the pw-changed field, then check whether or not a date has been stored in the user before
    and then maybe increase the serial."""

    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="auth_expire",
            title=_("Authentication expiration"),
            help_text=_(
                "This plug-in fetches all information which is needed to check whether or not an already authenticated user should be de-authenticated, e.g. because the password has changed in LDAP or the account has been locked."
            ),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return []

    @property
    @override
    def multisite_attributes(self) -> list[str]:
        return ["ldap_pw_last_changed", "ldap_locked_in_ad"]

    @property
    @override
    def non_contact_attributes(self) -> list[str]:
        return ["ldap_pw_last_changed", "ldap_locked_in_ad"]

    @override
    def needed_attributes(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
    ) -> list[str]:
        attrs = [params.get("attr", connection._ldap_attr("pw_changed")).lower()]  # noqa: SLF001

        # Fetch user account flags to check locking
        if connection._is_active_directory():  # noqa: SLF001
            attrs.append("useraccountcontrol")
        return attrs

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        _user_id: UserId,
        ldap_user: LDAPUserSpec,
        user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict:
        sync_attribute = cast(SyncAttribute, params)
        # Special handling for active directory: Is the user enabled / disabled?
        if connection._is_active_directory() and ldap_user.get("useraccountcontrol"):  # noqa: SLF001
            # see http://www.selfadsi.de/ads-attributes/user-userAccountControl.htm for details
            locked_in_ad = bool(int(ldap_user["useraccountcontrol"][0]) & 2)
            locked_in_cmk = user.get("locked", False)
            locked_by_ad = user.get("ldap_locked_in_ad", False)

            if locked_in_ad and not locked_in_cmk:
                # A disabled AD account locks the Checkmk user; remember that the
                # directory, not an administrator, set the lock.
                return {
                    "locked": True,
                    "ldap_locked_in_ad": True,
                    "serial": user.get("serial", 0) + 1,
                }
            if not locked_in_ad and locked_by_ad:
                # Only the lock the directory set is lifted again. A lock an
                # administrator set in Checkmk must keep the user out, whatever the
                # account state in the directory is (CMK-40515).
                return {
                    "locked": False,
                    "ldap_locked_in_ad": False,
                    "serial": user.get("serial", 0) + 1,
                }

        changed_attr = sync_attribute.get("attr", connection._ldap_attr("pw_changed")).lower()  # noqa: SLF001
        if changed_attr not in ldap_user:
            raise MKLDAPException(
                _(
                    'The "authentication expiration" attribute (%(changed_attr)s) could not be fetched '
                    "from the LDAP server for user %(ldap_user)s."
                )
                % {"changed_attr": changed_attr, "ldap_user": ldap_user}
            )

        # For keeping this thing simple, we don't parse the date here. We just store
        # the last value of the field in the user data and invalidate the auth if the
        # value has been changed.

        if "ldap_pw_last_changed" not in user:
            return {"ldap_pw_last_changed": ldap_user[changed_attr][0]}  # simply store

        # Update data (and invalidate auth) if the attribute has changed
        if user["ldap_pw_last_changed"] != ldap_user[changed_attr][0]:
            return {
                "ldap_pw_last_changed": ldap_user[changed_attr][0],
                "serial": user.get("serial", 0) + 1,
            }

        return {}

    @override
    def parameters(self, connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=[
                (
                    "attr",
                    TextInput(
                        title=_("LDAP attribute to be used as indicator"),
                        help=_(
                            "When the value of this attribute changes for a user account, all "
                            "current authenticated sessions of the user are invalidated and the "
                            "user must login again. By default, this field uses the fields which "
                            "hold the time of the last password change of the user."
                        ),
                        default_value=lambda: ldap_attr_of_connection(connection, "pw_changed"),
                    ),
                ),
            ],
        )


# .
#   .--Pager---------------------------------------------------------------.
#   |                     ____                                             |
#   |                    |  _ \ __ _  __ _  ___ _ __                       |
#   |                    | |_) / _` |/ _` |/ _ \ '__|                      |
#   |                    |  __/ (_| | (_| |  __/ |                         |
#   |                    |_|   \__,_|\__, |\___|_|                         |
#   |                                |___/                                 |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginPager(LDAPAttributePlugin):
    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="pager",
            title=_("Pager"),
            help_text=_(
                "This plug-in synchronizes a field of the users LDAP account to the pager attribute "
                "of the Setup user accounts, which is then forwarded to the monitoring core and can be used "
                "for notifications. By default, the LDAP attribute <tt>mobile</tt> is used."
            ),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return ["pager"]

    @override
    def needed_attributes(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
    ) -> list[str]:
        return [params.get("attr", connection._ldap_attr("mobile")).lower()]  # noqa: SLF001

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        _user_id: UserId,
        ldap_user: LDAPUserSpec,
        _user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict[str, str]:
        sync_attribute = cast(SyncAttribute, params)
        attr = sync_attribute.get("attr", connection._ldap_attr("mobile")).lower()  # noqa: SLF001
        return {self.ident: ldap_user[attr][0]} if attr in ldap_user else {}

    @override
    def parameters(self, connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=[
                (
                    "attr",
                    TextInput(
                        title=_("LDAP attribute to sync"),
                        help=_("The LDAP attribute containing the pager number of the user."),
                        default_value=lambda: ldap_attr_of_connection(connection, "mobile"),
                    ),
                ),
            ],
        )


# .
#   .--Contactgroups-------------------------------------------------------.
#   |   ____            _             _                                    |
#   |  / ___|___  _ __ | |_ __ _  ___| |_ __ _ _ __ ___  _   _ _ __  ___   |
#   | | |   / _ \| '_ \| __/ _` |/ __| __/ _` | '__/ _ \| | | | '_ \/ __|  |
#   | | |__| (_) | | | | || (_| | (__| || (_| | | | (_) | |_| | |_) \__ \  |
#   |  \____\___/|_| |_|\__\__,_|\___|\__\__, |_|  \___/ \__,_| .__/|___/  |
#   |                                    |___/                |_|          |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginGroupsToContactgroups(LDAPAttributePlugin):
    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="groups_to_contactgroups",
            title=_("Contact group membership"),
            help_text=_(
                "Adds the user to contact groups based on the group memberships in LDAP. This "
                "plug-in adds the user only to existing contact groups while the name of the "
                "contact group must match the common name (cn) of the LDAP group."
            ),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return ["contactgroups"]

    @override
    def needed_attributes(
        self,
        _connection: LDAPUserConnector,
        _params: dict[str, Any],
    ) -> list[str]:
        return []

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        user_id: UserId,
        ldap_user: LDAPUserSpec,
        _user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict[str, list[str]]:
        groups_to_contactgroups = cast(GroupsToContactGroups, params)
        cg_names = list(load_contact_group_information().keys())
        return {
            "contactgroups": _get_groups_of_user(
                connection,
                user_id,
                ldap_user,
                cg_names,
                groups_to_contactgroups.get("nested", False),
                groups_to_contactgroups.get("other_connections", []),
            )
        }

    @override
    def parameters(self, _connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=_group_membership_parameters(),
        )


# .
#   .--Group-Attrs.--------------------------------------------------------.
#   |      ____                               _   _   _                    |
#   |     / ___|_ __ ___  _   _ _ __         / \ | |_| |_ _ __ ___         |
#   |    | |  _| '__/ _ \| | | | '_ \ _____ / _ \| __| __| '__/ __|        |
#   |    | |_| | | | (_) | |_| | |_) |_____/ ___ \ |_| |_| |  \__ \_       |
#   |     \____|_|  \___/ \__,_| .__/     /_/   \_\__|\__|_|  |___(_)      |
#   |                          |_|                                         |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginGroupAttributes(LDAPAttributePlugin):
    """Populate user attributes based on group memberships within LDAP"""

    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="groups_to_attributes",
            title=_("Groups to custom user attributes"),
            help_text=_(
                "Sets custom user attributes based on the group memberships in LDAP. This "
                "plug-in can be used to set custom user attributes to specified values "
                "for all users which are member of a group in LDAP. The specified group "
                "name must match the common name (CN) of the LDAP group."
            ),
        )

    @override
    def lock_attributes(self, params: dict[str, Any]) -> list[str]:
        attrs = []
        for group_spec in params["groups"]:
            attr_name, _value = group_spec["attribute"]
            attrs.append(attr_name)
        return attrs

    @override
    def needed_attributes(
        self,
        _connection: LDAPUserConnector,
        _params: dict[str, Any],
    ) -> list[str]:
        return []

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        user_id: UserId,
        ldap_user: LDAPUserSpec,
        user: UserSpec,
        user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict:
        groups_to_attributes = cast(GroupsToAttributes, params)
        # Which groups need to be checked whether or not the user is a member?
        cg_names = list({g["cn"] for g in groups_to_attributes["groups"]})

        # Get the group names the user is member of
        # Lowercased since the directory may return the dn/cn in a different case
        # than the group_spec["cn"] configured by the admin.
        groups = {
            g.lower()
            for g in _get_groups_of_user(
                connection,
                user_id,
                ldap_user,
                cg_names,
                groups_to_attributes.get("nested", False),
                groups_to_attributes.get("other_connections", []),
            )
        }

        def _is_member(group_spec: GroupsToSync) -> bool:
            return group_spec["cn"].lower() in groups

        # Now construct the user update dictionary
        update = {}
        user_attrs = dict(user_attributes)
        for group_spec in groups_to_attributes["groups"]:
            attr_name, value = group_spec["attribute"]
            if not _is_member(group_spec) and attr_name in user and attr_name in user_attrs:
                update[attr_name] = user_attrs[attr_name].valuespec().default_value()

        for group_spec in groups_to_attributes["groups"]:
            attr_name, value = group_spec["attribute"]
            if _is_member(group_spec):
                update[attr_name] = value

        return update

    @override
    def parameters(self, _connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=_group_membership_parameters()
            + [
                (
                    "groups",
                    ListOf(
                        valuespec=Dictionary(
                            elements=[
                                (
                                    "cn",
                                    LDAPDistinguishedName(
                                        title=_(
                                            "Group<nobr> </nobr>DN<nobr> </nobr>or<nobr> </nobr>CN"
                                        ),
                                        size=40,
                                        allow_empty=False,
                                    ),
                                ),
                                (
                                    "attribute",
                                    CascadingDropdown(
                                        title=_("Attribute to set"),
                                        choices=self._get_user_attribute_choices,
                                    ),
                                ),
                            ],
                            optional_keys=[],
                        ),
                        title=_("Groups to synchronize"),
                        help=_(
                            "Specify the groups to control the value of a given user attribute. If a user is "
                            "not a member of a group, the attribute will be left at its default value. When "
                            "a single attribute is set by multiple groups and a user is a member of multiple "
                            "of these groups, the later plug-in in the list will override the others."
                        ),
                        allow_empty=False,
                    ),
                ),
            ],
            required_keys=["groups"],
        )

    def _get_user_attribute_choices(self) -> Sequence[CascadingDropdownChoice]:
        return [
            (name, title, attr.valuespec())
            for name, attr in get_user_attributes(active_config.wato_user_attrs)
            if (title := attr.valuespec().title()) is not None  # TODO: Hmmm...
        ]


# .
#   .--Roles---------------------------------------------------------------.
#   |                       ____       _                                   |
#   |                      |  _ \ ___ | | ___  ___                         |
#   |                      | |_) / _ \| |/ _ \/ __|                        |
#   |                      |  _ < (_) | |  __/\__ \                        |
#   |                      |_| \_\___/|_|\___||___/                        |
#   |                                                                      |
#   '----------------------------------------------------------------------'


class LDAPAttributePluginGroupsToRoles(LDAPAttributePlugin):
    def __init__(self) -> None:
        super().__init__(
            builtin=True,
            ident="groups_to_roles",
            title=_("Roles"),
            help_text=_(
                "Configures the roles of the user depending on its group memberships "
                "in LDAP.<br><br>"
                "Please note: Additionally the user is assigned to the "
                '<a href="global_settings.py?varname=default_user_profile">Default Roles</a>. '
                "Deactivate them if unwanted."
            ),
        )

    @override
    def lock_attributes(self, _params: dict[str, Any]) -> list[str]:
        return ["roles"]

    @override
    def needed_attributes(
        self,
        _connection: LDAPUserConnector,
        _params: dict[str, Any],
    ) -> list[str]:
        return []

    @override
    def sync_func(
        self,
        connection: LDAPUserConnector,
        params: dict[str, Any],
        user_id: UserId,
        ldap_user: LDAPUserSpec,
        _user: UserSpec,
        _user_attributes: Sequence[tuple[str, UserAttribute]],
    ) -> dict[Literal["roles"], list[str]]:
        groups_to_roles = cast(GroupsToRoles, params)
        ldap_groups = self.fetch_needed_groups_for_groups_to_roles(connection, groups_to_roles)

        # posixGroup objects use the memberUid attribute to specify the group
        # memberships. This is the username instead of the users DN. So the
        # username needs to be used for filtering here.
        user_cmp_val = _get_group_member_cmp_val(connection, user_id, ldap_user)

        roles = []

        # Loop all roles mentioned in groups_to_roles (configured to be synchronized)
        for role_id, group_specs in groups_to_roles.items():
            if not isinstance(group_specs, list):
                group_specs = [group_specs]  # be compatible to old single group configs

            for group_spec in group_specs:
                if isinstance(group_spec, str):
                    name = group_spec  # be compatible to old config without connection spec
                elif not isinstance(group_spec, tuple):
                    continue  # skip non configured ones (old valuespecs allowed None)
                else:
                    name = group_spec[0]

                lookup = name.lower()
                group = ldap_groups.get(lookup)

                # if group could be found and user is a member, add the role
                if group is not None and user_cmp_val in group["members"]:
                    roles.append(role_id)

        # Take default roles from default user profile when the user got no role
        # by the role sync plugin
        if not roles:
            return {}

        return {"roles": roles}

    def fetch_needed_groups_for_groups_to_roles(
        self,
        connection: LDAPUserConnector,
        params: GroupsToRoles,
    ) -> dict[str, dict[str, str | list[str]]]:
        """Load the needed LDAP groups, which match the DNs or CNs provided in the configuration"""
        groups_to_fetch: dict[str, dict[str, list[str]]] = {}

        def _add_group_to_fetch(name: str, connection_id: str) -> None:
            key = "dn" if "=" in name else "cn"
            groups_to_fetch.setdefault(
                connection_id, cast(dict[str, list[str]], {"dn": [], "cn": []})
            )[key].append(name.lower())

        for group_specs in params.values():
            if isinstance(group_specs, list):
                for group_spec in group_specs:
                    if isinstance(group_spec, tuple):
                        connection_id = (
                            group_spec[1] if group_spec[1] is not None else connection.id
                        )
                        name = group_spec[0]
                    else:
                        connection_id = connection.id
                        name = group_spec
                    _add_group_to_fetch(name, connection_id)
            elif isinstance(group_specs, str):
                # Need to be compatible to old config formats
                _add_group_to_fetch(group_specs, connection.id)

        nested = params.get("nested", False)
        ldap_groups = {}
        for connection_id, group_name in groups_to_fetch.items():
            conn = get_connection(connection_id)
            if conn is None:
                continue
            assert isinstance(conn, LDAPUserConnector)
            if group_name["dn"]:
                for dn, group in conn._get_group_memberships(  # noqa: SLF001
                    group_name["dn"], filt_attr="distinguishedname", nested=nested
                ).items():
                    ldap_groups[dn.lower()] = group
            if group_name["cn"]:
                for group in conn._get_group_memberships(group_name["cn"], nested=nested).values():  # noqa: SLF001
                    assert isinstance(group["cn"], str)
                    ldap_groups[group["cn"].lower()] = group

        return ldap_groups

    @override
    def parameters(self, _connection: LDAPUserConnector | None) -> Dictionary:
        return Dictionary(
            title=self.title,
            help=self.help,
            elements=self._list_roles_with_group_dn,
        )

    def _list_roles_with_group_dn(self) -> list[DictionaryEntry]:
        elements: list[DictionaryEntry] = []
        for role_id, role in load_roles().items():
            elements.append(
                (
                    role_id,
                    MigrateNotUpdated(
                        valuespec=ListOf(
                            valuespec=MigrateNotUpdated(
                                valuespec=Tuple(
                                    elements=[
                                        LDAPDistinguishedName(
                                            title=_(
                                                "Group<nobr> </nobr>DN<nobr> </nobr>or<nobr> </nobr>CN"
                                            ),
                                            size=80,
                                            allow_empty=False,
                                        ),
                                        DropdownChoice(
                                            title=_("Search<nobr> </nobr>in"),
                                            choices=_get_connection_choices,
                                            default_value=None,
                                        ),
                                    ],
                                ),
                                # convert old distinguished names to tuples
                                migrate=lambda v: (v,) if not isinstance(v, tuple) else v,
                            ),
                            title=role["alias"],
                            help=_(
                                "Define Distinguished Names or Common Names of the LDAP groups to add users this role. "
                                "e. g. <tt>CN=cmk-users,OU=groups,DC=example,DC=com</tt><br> or <tt>cmk-users</tt><br>"
                                "This group must be defined within the scope of the "
                                '<a href="wato.py?mode=ldap_config&varname=ldap_groupspec">LDAP Group Settings</a>.'
                            ),
                            movable=False,
                        ),
                        # convert old single distinguished names to list of :Ns
                        migrate=lambda v: [v] if not isinstance(v, list) else v,
                    ),
                )
            )

        elements.append(
            (
                "nested",
                FixedValue(
                    title=_(
                        "Handle nested group memberships (Active Directory only at the moment)"
                    ),
                    help=_(
                        "Once you enable this option, this plug-in will not only handle direct "
                        "group memberships, instead it will also dig into nested groups and treat "
                        "the members of those groups as contact group members as well. Please bear in mind "
                        "that this feature might increase the execution time of your LDAP sync."
                    ),
                    value=True,
                    totext=_("Nested group memberships are resolved"),
                ),
            )
        )
        return elements
