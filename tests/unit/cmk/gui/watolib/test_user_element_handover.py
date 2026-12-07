#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import override

import pytest

import cmk.utils.paths
from cmk.ccc import store
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.gui import visuals
from cmk.gui.customer import CustomerAPIStub
from cmk.gui.permissions import Permission, PermissionSection
from cmk.gui.role_types import CustomUserRole
from cmk.gui.type_defs import UserSpec
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.views.store import internal_view_to_runtime_view
from cmk.gui.watolib.user_element_handover import (
    element_kinds,
    ElementSnapshot,
    hand_over_published_elements,
    HandedOverElement,
    NewOwnerCandidates,
    NoCustomerSiteHandover,
    plan_handovers,
    preview_handovers,
    published_elements_of,
    PublishedElement,
    roles_to_check_for_instance_permissions,
    UnreadableElementFileError,
    users_needing_new_owner_choice,
)
from cmk.gui.watolib.user_element_kinds import is_published

LEAVING = UserId("leaving")
ALSO_LEAVING = UserId("also_leaving")
NEW_OWNER = UserId("new_owner")
OTHER_NEW_OWNER = UserId("other_new_owner")
OTHER = UserId("other")
FORCE_VIEWS = "general.force_views"


def _write(user_id: UserId, kind: str, elements: Mapping[str, object]) -> None:
    path = cmk.utils.paths.profile_dir / user_id / f"user_{kind}.mk"
    path.parent.mkdir(parents=True, exist_ok=True)
    store.save_object_to_file(path, elements)


def _read(user_id: UserId, kind: str) -> dict[str, object]:
    elements = store.load_object_from_file(
        cmk.utils.paths.profile_dir / user_id / f"user_{kind}.mk", default={}, debug=True
    )
    assert isinstance(elements, dict)
    return elements


def _permissions(granted: Mapping[UserId, Collection[str]]) -> UserPermissions:
    roles: dict[str, CustomUserRole] = {
        user_id: {
            "alias": user_id,
            "builtin": False,
            "basedon": "guest",
            "permissions": dict.fromkeys(permissions, True),
        }
        for user_id, permissions in granted.items()
    }
    return UserPermissions(
        roles=roles,
        permissions={},
        user_roles={user_id: [user_id] for user_id in granted},
        default_user_profile_roles=[],
    )


def _published(title: str) -> dict[str, object]:
    return {"title": title, "public": True}


def _views(
    views_of: Mapping[UserId, Mapping[str, object]], builtins: Collection[str] = ()
) -> ElementSnapshot:
    return ElementSnapshot(
        site_id=omd_site(),
        files={(owner, "views"): views for owner, views in views_of.items()},
        ids={
            "views": {(UserId.builtin(), name) for name in builtins}
            | {
                (owner, name)
                for owner, views in views_of.items()
                for name, view in views.items()
                if is_published(view)
            }
        },
    )


def _new_names(
    snapshot: ElementSnapshot,
    new_owners: Mapping[UserId, UserId],
    granted: Mapping[UserId, Collection[str]] | None = None,
) -> list[str]:
    return [
        item.new_name
        for item in plan_handovers(
            snapshot, new_owners, _permissions(granted or {}), element_kinds()
        )
    ]


def test_published_elements_lists_only_published_elements() -> None:
    _write(
        LEAVING,
        "views",
        {
            "shared": {"title": "Shared view", "public": True},
            "to_group": {"title": "Group view", "public": ("contact_groups", ["ops"])},
            "private": {"title": "Private view", "public": False},
        },
    )

    assert published_elements_of(LEAVING) == [
        PublishedElement(kind="views", name="shared", title="Shared view"),
        PublishedElement(kind="views", name="to_group", title="Group view"),
    ]


def test_published_elements_ignores_files_that_hold_no_element_kind() -> None:
    _write(LEAVING, "views", {"shared": {"title": "Shared view", "public": True}})
    _write(LEAVING, "bookmark_lists_unconverted", {"parked": {"title": "Parked", "public": True}})

    assert published_elements_of(LEAVING) == [
        PublishedElement(kind="views", name="shared", title="Shared view"),
    ]


def test_handover_moves_published_elements_to_the_new_owner() -> None:
    _write(
        LEAVING,
        "bookmark_lists",
        {"floor": {"title": "Floor", "public": True, "owner": LEAVING}},
    )

    hand_over_published_elements({LEAVING: NEW_OWNER}, _permissions({}))

    assert _read(NEW_OWNER, "bookmark_lists") == {
        "floor": {"title": "Floor", "public": True, "owner": NEW_OWNER, "name": "floor"}
    }


def test_handover_keeps_private_elements_with_the_deleted_user() -> None:
    _write(
        LEAVING,
        "bookmark_lists",
        {"mine": {"title": "Mine", "public": False}, "ours": {"title": "Ours", "public": True}},
    )

    hand_over_published_elements({LEAVING: NEW_OWNER}, _permissions({}))

    assert _read(LEAVING, "bookmark_lists") == {"mine": {"title": "Mine", "public": False}}


def test_handover_of_several_users_to_one_owner_keeps_the_elements_of_all() -> None:
    _write(LEAVING, "bookmark_lists", {"floor": _published("Floor")})
    _write(ALSO_LEAVING, "bookmark_lists", {"floor": _published("Also floor")})

    hand_over_published_elements({LEAVING: NEW_OWNER, ALSO_LEAVING: NEW_OWNER}, _permissions({}))

    assert set(_read(NEW_OWNER, "bookmark_lists")) == {
        "floor",
        "floor_1",
    }


def test_handed_over_views_are_visible_right_away(
    with_user: tuple[UserId, str], with_admin: tuple[UserId, str]
) -> None:
    leaving, new_owner = with_user[0], with_admin[0]
    _write(leaving, "views", {"cpu": {"title": "CPU", "public": True, "datasource": "hosts"}})
    visuals.load("views", {}, internal_view_to_runtime_view)

    hand_over_published_elements({leaving: new_owner}, _permissions({}))

    assert (new_owner, "cpu") in visuals.load("views", {}, internal_view_to_runtime_view)


@pytest.mark.parametrize("new_owner", [LEAVING, UserId.builtin()])
def test_handover_refuses_new_owners_that_would_lose_the_elements(new_owner: UserId) -> None:
    _write(LEAVING, "views", {"cpu": {"title": "CPU", "public": True}})

    with pytest.raises(ValueError):
        hand_over_published_elements({LEAVING: new_owner}, _permissions({}))

    assert _read(LEAVING, "views") == {"cpu": {"title": "CPU", "public": True}}


def test_handover_refuses_new_owners_that_hand_over_themselves() -> None:
    _write(LEAVING, "views", {"cpu": {"title": "CPU", "public": True}})

    with pytest.raises(ValueError):
        hand_over_published_elements({LEAVING: NEW_OWNER, NEW_OWNER: OTHER}, _permissions({}))

    assert _read(LEAVING, "views") == {"cpu": {"title": "CPU", "public": True}}


def _write_unreadable(user_id: UserId, kind: str) -> Path:
    path = cmk.utils.paths.profile_dir / user_id / f"user_{kind}.mk"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{'mine': \n")
    return path


def test_handover_keeps_a_file_of_the_new_owner_it_cannot_read() -> None:
    _write(LEAVING, "bookmark_lists", {"floor": _published("Floor")})
    unreadable = _write_unreadable(NEW_OWNER, "bookmark_lists")

    with pytest.raises(UnreadableElementFileError):
        hand_over_published_elements({LEAVING: NEW_OWNER}, _permissions({}))

    assert unreadable.read_text() == "{'mine': \n"
    assert _read(LEAVING, "bookmark_lists") == {"floor": _published("Floor")}


def test_handover_keeps_a_file_of_the_deleted_user_it_cannot_read() -> None:
    unreadable = _write_unreadable(LEAVING, "bookmark_lists")

    with pytest.raises(UnreadableElementFileError):
        hand_over_published_elements({LEAVING: NEW_OWNER}, _permissions({}))

    assert unreadable.read_text() == "{'mine': \n"


def test_preview_refuses_a_file_it_cannot_read_like_the_handover() -> None:
    _write(LEAVING, "bookmark_lists", {"floor": _published("Floor")})
    _write_unreadable(NEW_OWNER, "bookmark_lists")

    with pytest.raises(UnreadableElementFileError):
        preview_handovers({LEAVING: NEW_OWNER}, _permissions({}))


def test_preview_handovers_change_nothing() -> None:
    _write(LEAVING, "bookmark_lists", {"floor": _published("Floor")})

    preview_handovers({LEAVING: NEW_OWNER}, _permissions({}))

    assert _read(LEAVING, "bookmark_lists") == {"floor": _published("Floor")}
    assert _read(NEW_OWNER, "bookmark_lists") == {}


def test_a_handed_over_element_gets_a_free_id_if_the_new_owner_has_its_id() -> None:
    snapshot = _views(
        {
            NEW_OWNER: {"cpu": {"title": "Own"}, "cpu_1": {"title": "Own 1"}},
            LEAVING: {"cpu": _published("CPU")},
        }
    )

    planned = plan_handovers(snapshot, {LEAVING: NEW_OWNER}, _permissions({}), element_kinds())

    assert planned == [
        HandedOverElement(
            site_id=omd_site(),
            owner=LEAVING,
            new_owner=NEW_OWNER,
            kind="views",
            name="cpu",
            new_name="cpu_2",
            title="CPU",
        )
    ]


def _renamed_view(new_name: str) -> HandedOverElement:
    return HandedOverElement(
        site_id=omd_site(),
        owner=LEAVING,
        new_owner=NEW_OWNER,
        kind="views",
        name="cpu",
        new_name=new_name,
        title="CPU",
    )


def _role(permissions: Mapping[str, bool]) -> CustomUserRole:
    return {"alias": "Role", "builtin": False, "basedon": "guest", "permissions": dict(permissions)}


_VIEW_PERMISSIONS = {
    "view.cpu": Permission(
        section=PermissionSection(name="view", title="Views"),
        name="cpu",
        title="CPU",
        description="",
        defaults=["guest"],
    )
}


def test_roles_whose_setting_differs_for_the_new_id_are_named() -> None:
    item = _renamed_view("cpu_1")
    roles = {"restricted": _role({"view.cpu": False}), "unrestricted": _role({})}

    assert roles_to_check_for_instance_permissions(
        [item], roles, _VIEW_PERMISSIONS, element_kinds()
    ) == {item: ["restricted"]}


def test_roles_with_a_leftover_setting_for_the_new_id_are_named() -> None:
    item = _renamed_view("cpu_1")
    roles = {"stale": _role({"view.cpu_1": False})}

    assert roles_to_check_for_instance_permissions(
        [item], roles, _VIEW_PERMISSIONS, element_kinds()
    ) == {item: ["stale"]}


def test_roles_need_no_check_if_their_setting_is_the_default() -> None:
    roles = {"granted": _role({"view.cpu": True})}

    assert (
        roles_to_check_for_instance_permissions(
            [_renamed_view("cpu_1")], roles, _VIEW_PERMISSIONS, element_kinds()
        )
        == {}
    )


def test_roles_need_no_check_if_the_id_stays() -> None:
    roles = {"restricted": _role({"view.cpu": False})}

    assert (
        roles_to_check_for_instance_permissions(
            [_renamed_view("cpu")], roles, _VIEW_PERMISSIONS, element_kinds()
        )
        == {}
    )


@pytest.mark.parametrize(
    "leaving_may_override, new_owner_may_override, expected",
    [
        pytest.param(False, True, "allhosts_1", id="would start to replace the built-in for everyone"),
        pytest.param(True, False, "allhosts_1", id="would disappear behind the built-in"),
        pytest.param(True, True, "allhosts", id="keeps replacing the built-in"),
        pytest.param(False, False, "allhosts_1", id="would stay hidden behind the built-in"),
    ],
)  # fmt: skip
def test_handed_over_elements_replace_built_ins_only_as_before(
    leaving_may_override: bool, new_owner_may_override: bool, expected: str
) -> None:
    snapshot = _views({LEAVING: {"allhosts": _published("All hosts")}}, builtins=["allhosts"])
    granted = {
        LEAVING: {FORCE_VIEWS} if leaving_may_override else set(),
        NEW_OWNER: {FORCE_VIEWS} if new_owner_may_override else set(),
    }

    assert _new_names(snapshot, {LEAVING: NEW_OWNER}, granted) == [expected]


@pytest.mark.parametrize("may_override", [False, True])
def test_handed_over_elements_do_not_share_their_id_with_owners_of_the_same_rank(
    may_override: bool,
) -> None:
    snapshot = _views({LEAVING: {"cpu": _published("CPU")}, OTHER: {"cpu": _published("Other")}})
    permissions = {FORCE_VIEWS} if may_override else set()
    granted = {LEAVING: permissions, NEW_OWNER: permissions, OTHER: permissions}

    assert _new_names(snapshot, {LEAVING: NEW_OWNER}, granted) == ["cpu_1"]


def test_a_new_id_does_not_hide_elements_of_lower_ranked_users() -> None:
    snapshot = _views(
        {
            NEW_OWNER: {"cpu": {"title": "Own"}},
            LEAVING: {"cpu": _published("CPU")},
            OTHER: {"cpu_1": _published("Other CPU")},
        }
    )
    granted = {LEAVING: {FORCE_VIEWS}, NEW_OWNER: {FORCE_VIEWS}}

    assert _new_names(snapshot, {LEAVING: NEW_OWNER}, granted) == ["cpu_2"]


def test_a_new_id_does_not_take_the_id_of_elements_handed_over_with_it() -> None:
    snapshot = _views(
        {
            NEW_OWNER: {"cpu": {"title": "Own"}},
            LEAVING: {"cpu": _published("CPU"), "cpu_1": _published("CPU 1")},
        }
    )

    planned = plan_handovers(snapshot, {LEAVING: NEW_OWNER}, _permissions({}), element_kinds())

    assert [(item.name, item.new_name) for item in planned] == [
        ("cpu", "cpu_2"),
        ("cpu_1", "cpu_1"),
    ]


def test_elements_of_several_users_handed_over_to_one_owner_get_distinct_ids() -> None:
    snapshot = _views(
        {
            NEW_OWNER: {"cpu": {"title": "Own"}},
            LEAVING: {"cpu": _published("CPU")},
            ALSO_LEAVING: {"cpu": _published("Also CPU")},
        }
    )

    new_names = _new_names(snapshot, {LEAVING: NEW_OWNER, ALSO_LEAVING: NEW_OWNER})

    assert new_names == ["cpu_1", "cpu_2"]


def test_a_handover_counts_the_ids_given_to_earlier_users() -> None:
    snapshot = _views(
        {
            NEW_OWNER: {"cpu": _published("Own")},
            OTHER_NEW_OWNER: {"cpu": _published("Other own")},
            LEAVING: {"cpu": _published("CPU")},
            ALSO_LEAVING: {"cpu": _published("Also CPU")},
        }
    )

    new_names = _new_names(snapshot, {LEAVING: OTHER_NEW_OWNER, ALSO_LEAVING: NEW_OWNER})

    assert new_names == ["cpu_1", "cpu_2"]


def test_elements_of_several_users_handed_over_to_one_owner_share_a_free_id() -> None:
    snapshot = _views(
        {LEAVING: {"cpu": _published("CPU")}, ALSO_LEAVING: {"cpu": _published("Also CPU")}}
    )

    new_names = _new_names(snapshot, {LEAVING: NEW_OWNER, ALSO_LEAVING: NEW_OWNER})

    assert new_names == ["cpu_1", "cpu"]


def test_private_elements_of_other_users_do_not_take_the_id(
    with_user: tuple[UserId, str], with_admin: tuple[UserId, str]
) -> None:
    leaving, other = with_user[0], with_admin[0]
    _write(leaving, "bookmark_lists", {"floor": _published("Floor")})
    _write(other, "bookmark_lists", {"floor": {"title": "Own floor", "public": False}})

    planned = preview_handovers({leaving: NEW_OWNER}, _permissions({}))

    assert [item.new_name for item in planned] == ["floor"]


def _candidates(
    users: Mapping[UserId, UserSpec],
    granted: Collection[str] = (),
    users_to_delete: tuple[UserId, ...] = (LEAVING,),
) -> NewOwnerCandidates:
    return NewOwnerCandidates(
        users=users,
        users_to_delete=users_to_delete,
        api=CustomerAPIStub("community"),
        user_permissions=_permissions({NEW_OWNER: granted}),
        customer_site_handover=NoCustomerSiteHandover(),
        kinds=element_kinds(),
    )


@pytest.mark.parametrize(
    "kind, granted, reason",
    [
        pytest.param("views", {"general.publish_views"}, None, id="view publisher"),
        pytest.param("views", {"general.publish_views_to_groups"}, None, id="view publisher to groups"),
        pytest.param("views", set(), "new_owner is not allowed to publish Views", id="no permission to publish views"),
        pytest.param("bookmark_lists", {"general.publish_bookmark_list"}, None, id="page type publisher"),
    ],
)  # fmt: skip
def test_new_owner_must_be_allowed_to_publish_the_elements(
    kind: str, granted: set[str], reason: str | None
) -> None:
    candidates = _candidates({LEAVING: {}, NEW_OWNER: {}}, granted=granted)

    assert candidates.reject_reason(NEW_OWNER, from_user=LEAVING, kinds=(kind,)) == reason


@pytest.mark.parametrize(
    "locked, automation, also_deleted, reason",
    [
        pytest.param(True, False, False, "new_owner is locked", id="locked"),
        pytest.param(False, True, False, "new_owner is an automation user", id="automation user"),
        pytest.param(False, False, True, "new_owner is also being deleted", id="also deleted"),
    ],
)  # fmt: skip
def test_a_reject_reason_names_why(
    locked: bool, automation: bool, also_deleted: bool, reason: str
) -> None:
    candidates = _candidates(
        {LEAVING: {}, NEW_OWNER: {"locked": locked, "is_automation_user": automation}},
        granted={"general.publish_views"},
        users_to_delete=(LEAVING, NEW_OWNER) if also_deleted else (LEAVING,),
    )

    assert candidates.reject_reason(NEW_OWNER, from_user=LEAVING, kinds=("views",)) == reason


def test_users_to_delete_with_the_same_candidates_share_a_choice() -> None:
    candidates = _candidates(
        {LEAVING: {}, ALSO_LEAVING: {}, NEW_OWNER: {}},
        granted={"general.publish_views"},
        users_to_delete=(LEAVING, ALSO_LEAVING),
    )

    choices = candidates.choices({LEAVING: {"views"}, ALSO_LEAVING: {"views"}})

    assert choices.choice_of[LEAVING] == choices.choice_of[ALSO_LEAVING]
    assert choices.candidates == [[NEW_OWNER]]


class _TwoCustomerSites(NoCustomerSiteHandover):
    @override
    def sites_of(
        self, users_to_delete: Sequence[UserId], users: Mapping[UserId, UserSpec]
    ) -> Mapping[UserId, Sequence[SiteId]]:
        return {user_id: [SiteId("customer_site")] for user_id in users_to_delete}


def test_users_without_published_elements_need_no_new_owner_choice() -> None:
    assert not users_needing_new_owner_choice([LEAVING], {LEAVING: {}}, NoCustomerSiteHandover())


def test_users_that_may_have_elements_on_customer_sites_need_a_new_owner_choice() -> None:
    assert users_needing_new_owner_choice([LEAVING], {LEAVING: {}}, _TwoCustomerSites()) == [
        LEAVING
    ]
