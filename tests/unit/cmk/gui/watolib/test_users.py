#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects


from collections.abc import Generator, Mapping, Sequence
from datetime import datetime
from typing import cast, override

import pytest

from cmk.ccc import store
from cmk.ccc.site import SiteId
from cmk.ccc.user import UserId
from cmk.gui import userdb
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKAuthException, MKUserError
from cmk.gui.ldap_integration.ldap_connector import LDAPUserConnector, LDAPUserSpec
from cmk.gui.logged_in import LoggedInNobody, LoggedInSuperUser
from cmk.gui.permissions import all_permissions
from cmk.gui.session_context import _UserContext, SuperUserContext
from cmk.gui.type_defs import QuarantineInfo, UserSpec
from cmk.gui.user_connection_config_types import LDAPUserConnectionConfig, UserConnectionConfig
from cmk.gui.userdb import get_user_attributes
from cmk.gui.userdb.userdata import UserDataDiff
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.audit_log import AuditLogStore
from cmk.gui.watolib.paths import wato_var_dir
from cmk.gui.watolib.pending_changes import PendingChanges, PendingChangesStore
from cmk.gui.watolib.site_changes import SiteChanges
from cmk.gui.watolib.user_element_handover import (
    CustomerSiteHandover,
    CustomerSiteHandoverResult,
    HandedOverElement,
    NoCustomerSiteHandover,
    OrphanedElement,
)
from cmk.gui.watolib.users import (
    create_user,
    default_sites,
    delete_users,
    DeletedUsers,
    edit_user,
    make_user_diff_text,
    remove_custom_attribute_from_all_users,
)
from cmk.livestatus_client import SiteConfiguration, SiteConfigurations
from cmk.utils import paths
from tests.testlib.unit.gui.web_test_app import SetConfig


def _test_pending_changes() -> PendingChanges:
    return PendingChanges(
        activation_sites=active_config.sites,
        local_site=SITE1,
        acting_user=None,
        store=PendingChangesStore(),
        hooks=(),
    )


USER1_ID = UserId("user1")
USER2_ID = UserId("user2")

SITE1 = SiteId("1")
SITE2 = SiteId("2")
SITE3 = SiteId("3")

ALL_SITES = [SITE1, SITE2, SITE3]


def _reset_site_changes(sites: list[SiteId]) -> None:
    for site_id in sites:
        changes_mk = wato_var_dir() / f"replication_changes_{site_id}.mk"
        if changes_mk.exists():
            changes_mk.unlink()
        changes_mk.touch()


@pytest.fixture(name="sites")
def setup_site_changes(monkeypatch: pytest.MonkeyPatch) -> Generator[list[SiteId]]:
    def extend_site_context(m: pytest.MonkeyPatch) -> None:
        m.setattr(
            active_config,
            "sites",
            SiteConfigurations(
                {
                    site_id: SiteConfiguration(
                        id=site_id,
                        alias="No Site",
                        socket=("local", None),
                        disable_wato=True,
                        disabled=False,
                        insecure=False,
                        url_prefix=f"/{site_id}/",
                        multisiteurl="",
                        persist=False,
                        replicate_ec=False,
                        replicate_mkps=False,
                        replication=None,
                        timeout=5,
                        user_login=True,
                        proxy=None,
                        user_attribute_sync_connections="all",
                        status_host=None,
                        message_broker_port=5672,
                        is_trusted=False,
                    )
                    for site_id in ALL_SITES
                }
            ),
        )

    with monkeypatch.context() as m:
        extend_site_context(m)
        _reset_site_changes(ALL_SITES)
        yield ALL_SITES


def _changed_sites(sites: list[SiteId]) -> list[SiteId]:
    changed_sites = []
    for site_id in sites:
        if SiteChanges(site_id).read():
            changed_sites.append(site_id)
    return changed_sites


@pytest.mark.parametrize(
    "added_users, expected_changed_sites",
    [
        pytest.param(
            [
                (
                    USER1_ID,
                    UserSpec({"alias": "user1", "locked": False, "roles": []}),
                ),
            ],
            [SITE1, SITE2, SITE3],
            id="no sites => all sites change",
        ),
        pytest.param(
            [
                (
                    USER1_ID,
                    UserSpec(
                        {
                            "alias": "user1",
                            "locked": False,
                            "authorized_sites": [SITE1],
                            "roles": [],
                        }
                    ),
                )
            ],
            [SITE1],
            id="single site change",
        ),
        pytest.param(
            [
                (
                    USER1_ID,
                    UserSpec({"alias": "user1", "locked": False, "roles": []}),
                ),
                (
                    USER2_ID,
                    UserSpec(
                        {
                            "alias": "user2",
                            "locked": False,
                            "authorized_sites": [SITE1],
                            "roles": [],
                        }
                    ),
                ),
            ],
            [SITE1, SITE2, SITE3],
            id="all sites change because of one user",
        ),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_only_affected_sites_require_activation_when_adding_users(  # type: ignore[misc]
    sites: list[SiteId],
    added_users: list[tuple[UserId, UserSpec]],
    expected_changed_sites: list[SiteId],
) -> None:
    for added_user in added_users:
        user_id, userspec = added_user
        create_user(
            user_id,
            userspec,
            default_sites,
            get_user_attributes([]),
            [],
            pending_changes=_test_pending_changes(),
            use_git=False,
            acting_user=LoggedInSuperUser(),
            pprint_value=False,
        )
    all_users = userdb.load_users()
    assert user_id in all_users  # type: ignore[possibly-undefined]
    assert expected_changed_sites == _changed_sites(sites)


@pytest.mark.usefixtures("request_context")
def test_only_affected_sites_require_activation_when_changing_user(sites: list[SiteId]) -> None:
    # GIVEN one user added on site1
    create_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "authorized_sites": [SITE1], "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    _reset_site_changes(ALL_SITES)

    # WHEN "moving" this user to site2
    edit_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "authorized_sites": [SITE2], "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )

    # THEN both site1 and site2 should require activation
    assert _changed_sites(sites) == [SITE1, SITE2]


@pytest.mark.parametrize(
    "users_to_delete, expected_changed_sites",
    [
        pytest.param(
            [USER1_ID],
            [SITE1, SITE2, SITE3],
            id="global user",
        ),
        pytest.param(
            [USER2_ID],
            [SITE2],
            id="single user on single site",
        ),
        pytest.param(
            [USER1_ID, USER2_ID],
            [SITE1, SITE2, SITE3],
            id="two users, one global",
        ),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_only_affected_sites_require_activation_when_deleting_users(
    sites: list[SiteId], users_to_delete: list[UserId], expected_changed_sites: list[SiteId]
) -> None:
    # GIVEN "global" user1 and user2 on site2
    create_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    create_user(
        USER2_ID,
        UserSpec({"alias": "user2", "locked": False, "authorized_sites": [SITE2], "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    _reset_site_changes(ALL_SITES)

    # WHEN
    delete_users(
        users_to_delete,
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
        user_permissions=UserPermissions.from_config(active_config, all_permissions()),
        customer_site_handover=NoCustomerSiteHandover(),
        new_owners={},
    )

    # THEN
    all_users = userdb.load_users()
    assert not any(user_id in all_users for user_id in users_to_delete)
    assert expected_changed_sites == _changed_sites(sites)


def _create_user1_and_user2_on_site2_with_published_view() -> None:
    for user_id, spec in [
        (USER1_ID, UserSpec({"alias": "user1", "locked": False, "roles": ["admin"]})),
        (
            USER2_ID,
            UserSpec({"alias": "user2", "locked": False, "authorized_sites": [SITE2], "roles": []}),
        ),
    ]:
        create_user(
            user_id,
            spec,
            default_sites,
            get_user_attributes([]),
            [],
            pending_changes=_test_pending_changes(),
            use_git=False,
            acting_user=LoggedInSuperUser(),
            pprint_value=False,
        )
    store.save_object_to_file(
        paths.profile_dir / USER2_ID / "user_views.mk",
        {"cpu": {"title": "CPU", "public": True, "datasource": "hosts"}},
    )
    _reset_site_changes(ALL_SITES)


class _CustomerSites(NoCustomerSiteHandover):
    def __init__(
        self,
        handed_over: Sequence[HandedOverElement] = (),
        failed: Mapping[SiteId, str] | None = None,
    ) -> None:
        self._result = CustomerSiteHandoverResult(handed_over=handed_over, failed=failed or {})
        self.asked = False

    @override
    def sites_of(
        self, users_to_delete: Sequence[UserId], users: Mapping[UserId, UserSpec]
    ) -> Mapping[UserId, Sequence[SiteId]]:
        return {user_id: [CUSTOMER_SITE] for user_id in users_to_delete}

    @override
    def hand_over(
        self, new_owners: Mapping[UserId, UserId], users: Mapping[UserId, UserSpec]
    ) -> CustomerSiteHandoverResult:
        self.asked = True
        return self._result


CUSTOMER_SITE = SiteId("customer_site")
CUSTOMER_SITE_ELEMENT = HandedOverElement(
    site_id=CUSTOMER_SITE,
    owner=USER2_ID,
    new_owner=USER1_ID,
    kind="views",
    name="mem",
    new_name="mem",
    title="Memory",
)


def _delete_user2(
    new_owner: UserId | None, customer_site_handover: CustomerSiteHandover | None = None
) -> DeletedUsers:
    return delete_users(
        [USER2_ID],
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
        user_permissions=UserPermissions.from_config(active_config, all_permissions()),
        customer_site_handover=customer_site_handover or NoCustomerSiteHandover(),
        new_owners={USER2_ID: new_owner} if new_owner else {},
    )


@pytest.mark.usefixtures("request_context")
def test_new_owner_takes_over_published_elements_of_deleted_user(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    _delete_user2(new_owner=USER1_ID)

    assert "cpu" in store.load_object_from_file(
        paths.profile_dir / USER1_ID / "user_views.mk", default={}, debug=True
    )


@pytest.mark.usefixtures("request_context")
def test_handing_over_elements_to_a_global_user_requires_activation_on_all_sites(
    sites: list[SiteId],
) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    _delete_user2(new_owner=USER1_ID)

    assert _changed_sites(sites) == ALL_SITES


@pytest.mark.usefixtures("request_context")
def test_handing_over_elements_requires_activation_only_on_the_sites_of_the_new_owner(
    sites: list[SiteId],
) -> None:
    _create_user1_and_user2_on_site2_with_published_view()
    edit_user(
        USER1_ID,
        UserSpec(
            {"alias": "user1", "locked": False, "authorized_sites": [SITE1], "roles": ["admin"]}
        ),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    _reset_site_changes(ALL_SITES)

    _delete_user2(new_owner=USER1_ID)

    assert _changed_sites(sites) == [SITE1, SITE2]


@pytest.mark.usefixtures("request_context")
def test_deleted_user_cannot_be_its_own_new_owner(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    with pytest.raises(MKUserError):
        _delete_user2(new_owner=USER2_ID)

    assert USER2_ID in userdb.load_users()


@pytest.mark.usefixtures("request_context")
def test_deleting_a_user_keeps_it_when_a_file_of_the_new_owner_cannot_be_read(
    sites: list[SiteId],
) -> None:
    _create_user1_and_user2_on_site2_with_published_view()
    (paths.profile_dir / USER1_ID).mkdir(parents=True, exist_ok=True)
    (paths.profile_dir / USER1_ID / "user_views.mk").write_text("{")

    with pytest.raises(MKUserError):
        _delete_user2(new_owner=USER1_ID)

    assert USER2_ID in userdb.load_users()


def _audit_texts() -> list[str]:
    return [str(entry.text) for entry in AuditLogStore().read()]


@pytest.mark.usefixtures("request_context")
def test_elements_without_a_new_owner_are_reported(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    result = _delete_user2(new_owner=None)

    assert result.orphaned == [
        OrphanedElement(owner=USER2_ID, kind="views", name="cpu", title="CPU")
    ]


@pytest.mark.usefixtures("request_context")
def test_handed_over_elements_are_audited(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    _delete_user2(new_owner=USER1_ID)

    assert any(
        text.startswith(
            f"Handed over published element 'cpu' (views) of user {USER2_ID} to {USER1_ID}"
        )
        for text in _audit_texts()
    )


@pytest.mark.usefixtures("request_context")
def test_elements_without_a_new_owner_are_audited(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    _delete_user2(new_owner=None)

    assert any(
        text.startswith(f"Published element 'cpu' (views) of user {USER2_ID} is no longer")
        for text in _audit_texts()
    )


@pytest.mark.usefixtures("request_context")
def test_elements_on_customer_sites_are_handed_over_there(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    result = _delete_user2(
        new_owner=USER1_ID,
        customer_site_handover=_CustomerSites(handed_over=[CUSTOMER_SITE_ELEMENT]),
    )

    assert CUSTOMER_SITE_ELEMENT in result.handed_over
    assert USER2_ID not in userdb.load_users()


@pytest.mark.usefixtures("request_context")
def test_a_customer_site_failing_to_hand_over_prevents_the_deletion(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    with pytest.raises(MKUserError, match="customer_site \\(timed out\\)\\. "):
        _delete_user2(
            new_owner=USER1_ID,
            customer_site_handover=_CustomerSites(failed={CUSTOMER_SITE: "timed out."}),
        )

    assert USER2_ID in userdb.load_users()
    assert not (paths.profile_dir / USER1_ID / "user_views.mk").exists()


@pytest.mark.usefixtures("request_context")
def test_an_unreadable_file_on_this_site_stops_before_the_customer_sites(
    sites: list[SiteId],
) -> None:
    _create_user1_and_user2_on_site2_with_published_view()
    (paths.profile_dir / USER1_ID).mkdir(parents=True, exist_ok=True)
    (paths.profile_dir / USER1_ID / "user_views.mk").write_text("{")
    customer_site = _CustomerSites(handed_over=[CUSTOMER_SITE_ELEMENT])

    with pytest.raises(MKUserError, match="cannot be read"):
        _delete_user2(new_owner=USER1_ID, customer_site_handover=customer_site)

    assert not customer_site.asked


@pytest.mark.usefixtures("request_context")
def test_elements_on_customer_sites_without_a_new_owner_are_audited(sites: list[SiteId]) -> None:
    _create_user1_and_user2_on_site2_with_published_view()

    _delete_user2(new_owner=None, customer_site_handover=_CustomerSites())

    assert any(
        text.startswith(f"Published elements of user {USER2_ID} on sites {CUSTOMER_SITE}")
        for text in _audit_texts()
    )


CUSTOM_ATTR_NAME = "my_custom_attr"


def _add_custom_attr_to_user(user_id: UserId, attr_name: str, value: str) -> None:
    """Inject a raw custom attribute into a user's stored spec, bypassing UserData."""
    all_users = userdb.load_users(lock=True)
    all_users[user_id] = cast(UserSpec, {**all_users[user_id], attr_name: value})
    userdb.save_users(
        all_users,
        get_user_attributes([]),
        [],
        now=datetime.now(),
        pprint_value=False,
        call_users_saved_hook=False,
        changed_users=[user_id],
    )


@pytest.mark.usefixtures("request_context")
def test_remove_custom_attribute_only_touches_affected_users(sites: list[SiteId]) -> None:
    # GIVEN user1 has the custom attribute, user2 does not
    create_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    create_user(
        USER2_ID,
        UserSpec({"alias": "user2", "locked": False, "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    _add_custom_attr_to_user(USER1_ID, CUSTOM_ATTR_NAME, "some_value")
    _reset_site_changes(ALL_SITES)

    # WHEN
    with SuperUserContext():
        remove_custom_attribute_from_all_users(
            CUSTOM_ATTR_NAME,
            default_sites,
            get_user_attributes([]),
            [],
            pending_changes=PendingChanges(
                activation_sites=active_config.sites,
                local_site=SITE1,
                acting_user=None,
                store=PendingChangesStore(),
                hooks=(),
            ),
            use_git=False,
            pprint_value=False,
        )

    # THEN user1 lost the attribute; user2 is completely untouched
    all_users = userdb.load_users()
    assert CUSTOM_ATTR_NAME not in all_users[USER1_ID]
    assert CUSTOM_ATTR_NAME not in all_users[USER2_ID]
    assert all_users[USER2_ID]["alias"] == "user2"


@pytest.mark.parametrize(
    "user1_has_attr, expected_changed_sites",
    [
        pytest.param(True, [SITE1], id="only user1-site changes when user1 has attribute"),
        pytest.param(False, [], id="no sites change when no user has attribute"),
    ],
)
@pytest.mark.usefixtures("request_context")
def test_remove_custom_attribute_only_affected_sites_require_activation(
    sites: list[SiteId],
    user1_has_attr: bool,
    expected_changed_sites: list[SiteId],
) -> None:
    # GIVEN user1 on site1, user2 on site2
    create_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "authorized_sites": [SITE1], "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    create_user(
        USER2_ID,
        UserSpec({"alias": "user2", "locked": False, "authorized_sites": [SITE2], "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    if user1_has_attr:
        _add_custom_attr_to_user(USER1_ID, CUSTOM_ATTR_NAME, "some_value")
    _reset_site_changes(ALL_SITES)

    # WHEN
    with SuperUserContext():
        remove_custom_attribute_from_all_users(
            CUSTOM_ATTR_NAME,
            default_sites,
            get_user_attributes([]),
            [],
            pending_changes=PendingChanges(
                activation_sites=active_config.sites,
                local_site=SITE1,
                acting_user=None,
                store=PendingChangesStore(),
                hooks=(),
            ),
            use_git=False,
            pprint_value=False,
        )

    # THEN
    assert expected_changed_sites == _changed_sites(sites)


@pytest.mark.usefixtures("request_context")
def test_remove_custom_attribute_requires_permissions(sites: list[SiteId]) -> None:
    # GIVEN a user with the custom attribute
    create_user(
        USER1_ID,
        UserSpec({"alias": "user1", "locked": False, "roles": []}),
        default_sites,
        get_user_attributes([]),
        [],
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )
    _add_custom_attr_to_user(USER1_ID, CUSTOM_ATTR_NAME, "some_value")

    # WHEN called without permissions, THEN it raises
    with _UserContext(LoggedInNobody()), pytest.raises(MKAuthException):
        remove_custom_attribute_from_all_users(
            CUSTOM_ATTR_NAME,
            default_sites,
            get_user_attributes([]),
            [],
            pending_changes=PendingChanges(
                activation_sites=active_config.sites,
                local_site=SITE1,
                acting_user=None,
                store=PendingChangesStore(),
                hooks=(),
            ),
            use_git=False,
            pprint_value=False,
        )


def test_audit_text_appends_changed_credentials() -> None:
    diff = UserDataDiff('Value of "alias" changed.', credentials_changed=True)

    assert make_user_diff_text(diff) == 'Value of "alias" changed.\nCredentials were changed.'


def test_audit_text_reports_changed_credentials_alone() -> None:
    diff = UserDataDiff("", credentials_changed=True)

    assert make_user_diff_text(diff) == "Credentials were changed."


def test_audit_text_reports_an_empty_diff_as_nothing_changed() -> None:
    diff = UserDataDiff("", credentials_changed=False)

    assert make_user_diff_text(diff) == "Nothing was changed."


# .--login lock-----------------------------------------------------------.
# |   An administrator may disable the login of any user, including one   |
# |   owned by an LDAP or SAML connection; the connectors then refuse to  |
# |   log the person in. CMK-40515.                                       |
# '----------------------------------------------------------------------'

_LDAP_CONNECTION = cast(
    LDAPUserConnectionConfig,
    {"type": "ldap", "id": "ldap_corp", "disabled": False, "active_plugins": {}},
)


# An Active Directory connection with the "Authentication expiration" plug-in,
# the one that locks and unlocks users following the account state in AD.
_AD_CONNECTION = cast(
    LDAPUserConnectionConfig,
    {
        "type": "ldap",
        "id": "ad_corp",
        "disabled": False,
        "directory_type": ("ad", {"connect_to": ("discover", {"domain": "corp.de"})}),
        "active_plugins": {"auth_expire": {}},
    },
)
_AD_ACCOUNT_ENABLED: LDAPUserSpec = {"useraccountcontrol": ["512"], "pwdlastset": ["1"]}


def _create(
    user_id: UserId, spec: UserSpec, connections: Sequence[UserConnectionConfig] = ()
) -> None:
    create_user(
        user_id,
        spec,
        default_sites,
        get_user_attributes([]),
        connections,
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )


def _edit(
    user_id: UserId, spec: UserSpec, connections: Sequence[UserConnectionConfig] = ()
) -> None:
    edit_user(
        user_id,
        spec,
        default_sites,
        get_user_attributes([]),
        connections,
        pending_changes=_test_pending_changes(),
        use_git=False,
        acting_user=LoggedInSuperUser(),
        pprint_value=False,
    )


@pytest.mark.usefixtures("request_context")
def test_lock_of_connector_managed_user_can_be_toggled(set_config: SetConfig) -> None:
    with set_config(user_connections=[_LDAP_CONNECTION]):
        _create(USER1_ID, UserSpec(alias="user1", connector="ldap_corp", locked=False, roles=[]))

        _edit(USER1_ID, UserSpec(alias="user1", connector="ldap_corp", locked=True, roles=[]))

        assert userdb.load_users()[USER1_ID]["locked"] is True


def _edited_copy(user_id: UserId, **changes: object) -> UserSpec:
    """Setup and the REST API both edit a copy of the stored record."""
    return cast(UserSpec, {**userdb.load_users()[user_id], **changes})


@pytest.mark.usefixtures("request_context")
def test_editing_a_user_keeps_the_lock_the_directory_set(set_config: SetConfig) -> None:
    """AD disables the account, an administrator edits the user, AD enables the account."""
    with set_config(user_connections=[_AD_CONNECTION]):
        _create(
            USER1_ID,
            UserSpec(
                alias="user1", connector="ad_corp", locked=True, ldap_locked_in_ad=True, roles=[]
            ),
            connections=[_AD_CONNECTION],
        )

        _edit(USER1_ID, _edited_copy(USER1_ID, alias="User One"), connections=[_AD_CONNECTION])

        user = userdb.load_users()[USER1_ID]
        LDAPUserConnector(_AD_CONNECTION).execute_active_sync_plugins(
            USER1_ID, _AD_ACCOUNT_ENABLED, user, get_user_attributes([])
        )
        assert user["locked"] is False


@pytest.mark.usefixtures("request_context")
def test_editing_a_user_keeps_the_quarantine_marker(set_config: SetConfig) -> None:
    quarantine = QuarantineInfo(
        quarantined_on=123, connection_id="ldap_corp", locked_before_quarantine=False
    )
    with set_config(user_connections=[_LDAP_CONNECTION]):
        _create(
            USER1_ID,
            UserSpec(
                alias="user1",
                connector="ldap_corp",
                locked=True,
                ldap_quarantine=quarantine,
                roles=[],
            ),
        )

        _edit(USER1_ID, _edited_copy(USER1_ID, alias="User One"))

        assert userdb.load_users()[USER1_ID]["ldap_quarantine"] == quarantine
