#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Hand over the published elements of a user to another user.

Views, dashboards, reports and all page types (graph collections, maps, ...) are stored per
owner in ``user_<kind>.mk`` files of the owner's profile directory. They are only loaded while
the owner exists, so deleting a user takes everything the user published away from everyone.
"""

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import override, Protocol

import cmk.utils.paths
from cmk.ccc import fileio, store
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.gui.customer import ABCCustomerAPI, CustomerIdOrGlobal
from cmk.gui.default_name import unique_clone_increment_suggestion
from cmk.gui.i18n import _
from cmk.gui.logged_in import save_user_file
from cmk.gui.permissions import Permission
from cmk.gui.role_types import BuiltInUserRole, CustomUserRole
from cmk.gui.type_defs import AnnotatedUserId, UserSpec
from cmk.gui.utils.roles import is_user_with_publish_permissions, UserPermissions
from cmk.gui.watolib.user_element_kinds import (
    ElementKind,
    is_published,
    user_element_kind_provider_registry,
)


class UnreadableElementFileError(Exception):
    """A file of elements to hand over can't be read. Writing it would drop the elements in it."""

    def __init__(self, user_id: UserId, kind: ElementKind) -> None:
        super().__init__(
            _(
                "Cannot hand over published elements because the %(kind)s file of %(user)s "
                "cannot be read."
            )
            % {"kind": kind.title, "user": user_id}
        )


@dataclass(frozen=True)
class PublishedElement:
    kind: str
    """The element type as named by its file, e.g. "views" or "graph_collections"."""
    name: str
    title: str


@dataclass(frozen=True)
class NewOwnerChoices:
    """The users to delete, grouped by the users that may take over their elements.

    Who may take over only depends on the customer scope and the kinds of elements, so a few
    groups cover many users to delete."""

    choice_of: Mapping[UserId, int]
    candidates: Sequence[Sequence[UserId]]


@dataclass(frozen=True)
class HandedOverElement:
    """An element handed over to a new owner."""

    site_id: SiteId
    owner: AnnotatedUserId
    new_owner: AnnotatedUserId
    kind: str
    name: str
    """The ID of the element at its previous owner."""
    new_name: str
    """The ID at the new owner. Differs from ``name`` if that one is already taken."""
    title: str


@dataclass(frozen=True, kw_only=True)
class ElementSnapshot:
    """What a handover is planned on: the element files of the users involved and the IDs."""

    site_id: SiteId
    """The site holding the files."""

    files: Mapping[tuple[UserId, str], Mapping[str, object]]
    """The content of the ``user_<kind>.mk`` files by owner and kind name."""
    ids: Mapping[str, Collection[tuple[UserId, str]]]
    """The IDs of all elements of the kinds to hand over by kind name, see ``ElementKind.ids``."""


@dataclass(frozen=True)
class OrphanedElement:
    """A published element on this site whose owner was deleted without a new owner."""

    owner: UserId
    kind: str
    name: str
    title: str


@dataclass(frozen=True, kw_only=True)
class CustomerSiteHandoverResult:
    """What the customer sites handed over, and which of them failed to."""

    handed_over: Sequence[HandedOverElement]
    failed: Mapping[SiteId, str]
    """The error of each site that handed over nothing."""


class CustomerSiteHandover(Protocol):
    """Hands over the published elements that only live on the customer sites.

    With multi-tenancy, the configuration synchronization leaves the user files of some users
    untouched on the sites of their customer, so the elements these users publish there are handed
    over on these sites."""

    def keeps_files_on_customer_sites(self, user: UserSpec) -> bool:
        """Whether the configuration synchronization leaves the files of the user untouched on the
        sites of its customer. Only users that agree on this may take over each other's elements."""
        ...

    def sites_of(
        self, users_to_delete: Sequence[UserId], users: Mapping[UserId, UserSpec]
    ) -> Mapping[UserId, Sequence[SiteId]]:
        """The sites that may hold published elements of the users."""
        ...

    def hand_over(
        self, new_owners: Mapping[UserId, UserId], users: Mapping[UserId, UserSpec]
    ) -> CustomerSiteHandoverResult:
        """Hand over on all sites of the users.

        Sites that fail don't stop the others, so that the result also names what was handed over
        before the deletion stops."""
        ...


class NoCustomerSiteHandover(CustomerSiteHandover):
    """For editions without customer sites."""

    @override
    def keeps_files_on_customer_sites(self, user: UserSpec) -> bool:
        return False

    @override
    def sites_of(
        self, users_to_delete: Sequence[UserId], users: Mapping[UserId, UserSpec]
    ) -> Mapping[UserId, Sequence[SiteId]]:
        return {}

    @override
    def hand_over(
        self, new_owners: Mapping[UserId, UserId], users: Mapping[UserId, UserSpec]
    ) -> CustomerSiteHandoverResult:
        return CustomerSiteHandoverResult(handed_over=[], failed={})


def element_kinds() -> dict[str, ElementKind]:
    return {
        kind.name: kind
        for provider in user_element_kind_provider_registry.values()
        for kind in provider.kinds()
    }


def published_elements_of(user_id: UserId) -> list[PublishedElement]:
    return [
        PublishedElement(kind=kind.name, name=name, title=_title(name, item))
        for kind, path in _element_files(user_id)
        for name, item in _only_published(_load(path)).items()
    ]


def has_published_elements(user_id: UserId) -> bool:
    return any(_only_published(_load(path)) for _kind, path in _element_files(user_id))


def hand_over_published_elements(
    new_owners: Mapping[UserId, UserId], user_permissions: UserPermissions
) -> list[HandedOverElement]:
    """Move the published elements of each user to the profile files of its new owner.

    Answers what was moved under which ID, so that callers can tell the user."""
    _check_new_owners(new_owners)
    kinds = element_kinds()
    kinds_of = _kinds_to_hand_over(new_owners, kinds)
    files = _files_to_change(new_owners, kinds_of)
    ids = _ids(kinds_of, kinds)
    with ExitStack() as stack:
        # Sorted, so that handovers in opposite directions can't deadlock.
        for user_id, kind_name in sorted(files):
            stack.enter_context(fileio.locked(_element_file(user_id, kind_name)))
        snapshot = ElementSnapshot(site_id=omd_site(), files=_load_files(files, kinds), ids=ids)
        handed_over = plan_handovers(snapshot, new_owners, user_permissions, kinds)
        changed = _after_handover(snapshot, handed_over)
        try:
            # The new owners first: a failure in between must not lose the elements.
            for (user_id, kind_name), elements in sorted(
                changed.items(), key=lambda entry: entry[0][0] in new_owners
            ):
                save_user_file(f"user_{kind_name}", elements, user_id)
        finally:
            for kind_name in ids:
                kinds[kind_name].invalidate_caches()
    return handed_over


def preview_handovers(
    new_owners: Mapping[UserId, UserId], user_permissions: UserPermissions
) -> list[HandedOverElement]:
    """What handing over on this site would do, without changing anything."""
    kinds = element_kinds()
    kinds_of = _kinds_to_hand_over(new_owners, kinds)
    snapshot = ElementSnapshot(
        site_id=omd_site(),
        files=_load_files(_files_to_change(new_owners, kinds_of), kinds),
        ids=_ids(kinds_of, kinds),
    )
    return plan_handovers(snapshot, new_owners, user_permissions, kinds)


def check_element_files_readable(new_owners: Mapping[UserId, UserId]) -> None:
    """Raise ``UnreadableElementFileError`` for a file a handover on this site would change."""
    kinds = element_kinds()
    _load_files(_files_to_change(new_owners, _kinds_to_hand_over(new_owners, kinds)), kinds)


def plan_handovers(
    snapshot: ElementSnapshot,
    new_owners: Mapping[UserId, UserId],
    user_permissions: UserPermissions,
    kinds: Mapping[str, ElementKind],
) -> list[HandedOverElement]:
    """Which published elements move to which new owner, and the IDs they get there.

    Users are handed over one after the other, each one seeing the IDs the earlier ones got."""
    _check_new_owners(new_owners)
    ids = {kind: set(kind_ids) for kind, kind_ids in snapshot.ids.items()}
    names = {key: set(elements) for key, elements in snapshot.files.items()}
    planned: list[HandedOverElement] = []
    for from_user, to_user in new_owners.items():
        for kind_name, kind_ids in ids.items():
            published_elements = _only_published(snapshot.files.get((from_user, kind_name), {}))
            if not published_elements:
                continue
            kind = kinds[kind_name]
            items = _plan(
                snapshot.site_id,
                kind,
                published_elements,
                names.setdefault((to_user, kind_name), set()),
                _taken_ids(kind, kind_ids, from_user, to_user, user_permissions),
                from_user,
                to_user,
            )
            kind_ids.difference_update((from_user, item.name) for item in items)
            kind_ids.update((to_user, item.new_name) for item in items)
            planned.extend(items)
    return planned


def roles_to_check_for_instance_permissions(
    handed_over: Iterable[HandedOverElement],
    roles: Mapping[str, BuiltInUserRole | CustomUserRole],
    permissions: Mapping[str, Permission],
    kinds: Mapping[str, ElementKind],
) -> dict[HandedOverElement, list[str]]:
    """The roles to check per renamed element.

    Settings for the instance permission of the previous ID don't carry over to the new ID,
    which may also have a leftover setting of its own."""
    to_check: dict[HandedOverElement, list[str]] = {}
    for item in handed_over:
        if item.name == item.new_name or (kind := kinds.get(item.kind)) is None:
            continue
        previous = kind.instance_permission(item.name)
        new = kind.instance_permission(item.new_name)
        if role_ids := sorted(
            role_id
            for role_id, role in roles.items()
            if _setting_differs(role_id, role, previous, new, permissions)
        ):
            to_check[item] = role_ids
    return to_check


def _setting_differs(
    role_id: str,
    role: BuiltInUserRole | CustomUserRole,
    previous: str,
    new: str,
    permissions: Mapping[str, Permission],
) -> bool:
    settings = role["permissions"]
    if previous not in settings and new not in settings:
        return False
    default = _default(role_id, role, permissions.get(previous))
    return settings.get(previous, default) != settings.get(new, default)


def _default(
    role_id: str, role: BuiltInUserRole | CustomUserRole, permission: Permission | None
) -> bool | None:
    # The permission of the new ID gets the defaults of the previous one, if this site knows it.
    if permission is None:
        return None
    return (role_id if role["builtin"] else role["basedon"]) in permission.defaults


def _check_new_owners(new_owners: Mapping[UserId, UserId]) -> None:
    # Callers check the new owner first; a call that skipped it must not silently lose the elements.
    for from_user, to_user in new_owners.items():
        if not from_user or not to_user or from_user == to_user or to_user in new_owners:
            raise ValueError(f"Cannot hand over elements from {from_user!r} to {to_user!r}")


def _kinds_to_hand_over(
    new_owners: Mapping[UserId, UserId], kinds: Mapping[str, ElementKind]
) -> dict[UserId, list[str]]:
    """Decided before locking: elements published while handing over stay where they are."""
    return {
        from_user: [
            name
            for name, kind in sorted(kinds.items())
            if _only_published(_load_to_change(from_user, kind))
        ]
        for from_user in new_owners
    }


def _files_to_change(
    new_owners: Mapping[UserId, UserId], kinds_of: Mapping[UserId, Sequence[str]]
) -> set[tuple[UserId, str]]:
    return {
        (user_id, kind_name)
        for from_user, to_user in new_owners.items()
        for kind_name in kinds_of[from_user]
        for user_id in (from_user, to_user)
    }


def _ids(
    kinds_of: Mapping[UserId, Sequence[str]], kinds: Mapping[str, ElementKind]
) -> dict[str, frozenset[tuple[UserId, str]]]:
    return {
        name: frozenset(kinds[name].ids())
        for name in sorted({name for names in kinds_of.values() for name in names})
    }


def _load_files(
    files: Collection[tuple[UserId, str]], kinds: Mapping[str, ElementKind]
) -> dict[tuple[UserId, str], dict[str, object]]:
    return {
        (user_id, kind_name): _load_to_change(user_id, kinds[kind_name])
        for user_id, kind_name in files
    }


def _after_handover(
    snapshot: ElementSnapshot, handed_over: Sequence[HandedOverElement]
) -> dict[tuple[UserId, str], dict[str, object]]:
    """The element files that change, as they are once the elements are handed over."""
    files: dict[tuple[UserId, str], dict[str, object]] = {}
    published_of: dict[tuple[UserId, str], dict[str, dict[str, object]]] = {}
    for item in handed_over:
        if (key := (item.owner, item.kind)) not in published_of:
            published_of[key] = _only_published(snapshot.files[key])
        source_elements = files.setdefault(key, dict(snapshot.files[key]))
        target_elements = files.setdefault(
            (item.new_owner, item.kind),
            dict(snapshot.files.get((item.new_owner, item.kind), {})),
        )
        del source_elements[item.name]
        target_elements[item.new_name] = {
            **published_of[key][item.name],
            "owner": item.new_owner,
            "name": item.new_name,
        }
    return files


@dataclass(frozen=True, kw_only=True)
class _TakenIds:
    reserved: frozenset[str]
    """The IDs the elements must not keep, so that they neither hide nor replace other elements."""
    in_use: frozenset[str]
    """The IDs a new ID must avoid, including those that other handed over elements keep."""


def _plan(
    site_id: SiteId,
    kind: ElementKind,
    published_elements: Mapping[str, dict[str, object]],
    used_names: set[str],
    taken: _TakenIds,
    from_user: UserId,
    to_user: UserId,
) -> list[HandedOverElement]:
    planned: list[HandedOverElement] = []
    for name, item in published_elements.items():
        new_name = (
            unique_clone_increment_suggestion(name, used_names | taken.in_use)
            if name in used_names or name in taken.reserved
            else name
        )
        used_names.add(new_name)
        planned.append(
            HandedOverElement(
                site_id=site_id,
                owner=from_user,
                new_owner=to_user,
                kind=kind.name,
                name=name,
                new_name=new_name,
                title=_title(name, item),
            )
        )
    return planned


def _taken_ids(
    kind: ElementKind,
    ids: Collection[tuple[UserId, str]],
    from_user: UserId,
    to_user: UserId,
    user_permissions: UserPermissions,
) -> _TakenIds:
    """The IDs the elements must not keep, and those a new ID must avoid.

    Deliberately more cautious than the rules by which visuals and page types pick among elements
    with the same ID: elements of owners who may override built-ins replace the built-ins and the
    elements of other users for everyone, and among owners of the same rank, visuals and page types
    pick differently.
    """

    def may_override(owner: UserId) -> bool:
        return user_permissions.user_may(owner, f"general.force_{kind.type_name}")

    others = [(owner, name) for owner, name in ids if owner != from_user]
    in_use = frozenset(name for _owner, name in ids)
    if may_override(from_user) and may_override(to_user):
        return _TakenIds(
            reserved=frozenset(
                name for owner, name in others if owner != UserId.builtin() and may_override(owner)
            ),
            in_use=in_use,
        )
    return _TakenIds(reserved=frozenset(name for _owner, name in others), in_use=in_use)


@dataclass(frozen=True, kw_only=True)
class NewOwnerCandidates:
    """Who may take over the published elements of the users to delete."""

    users: Mapping[UserId, UserSpec]
    users_to_delete: Collection[UserId]
    api: ABCCustomerAPI
    user_permissions: UserPermissions
    customer_site_handover: CustomerSiteHandover
    kinds: Mapping[str, ElementKind]
    """The kinds of elements by name, see ``element_kinds``."""

    def choices(self, kinds_of: Mapping[UserId, Collection[str]]) -> NewOwnerChoices:
        choice_of: dict[UserId, int] = {}
        candidates: list[list[UserId]] = []
        index_of: dict[tuple[_Scope, frozenset[str]], int] = {}
        for user_id, kinds in kinds_of.items():
            key = (self._scope(self.users[user_id]), frozenset(kinds))
            if key not in index_of:
                index_of[key] = len(candidates)
                candidates.append(
                    sorted(
                        candidate
                        for candidate in self.users
                        if self.reject_reason(candidate, from_user=user_id, kinds=kinds) is None
                    )
                )
            choice_of[user_id] = index_of[key]
        return NewOwnerChoices(choice_of=choice_of, candidates=candidates)

    def reject_reason(
        self, new_owner: UserId, *, from_user: UserId, kinds: Collection[str]
    ) -> str | None:
        """Why the new owner can't keep the published elements of the deleted user available.

        The new owner has to be allowed to publish the elements: page types only show published
        elements to others while their owner may publish them, and the new owner should be able to
        keep all of them published. The new owner also has to share the customer scope: a global
        owner would show provider elements to every customer, and customer elements must never
        reach another customer.
        """
        if new_owner not in self.users:
            return _("%(user)s does not exist") % {"user": new_owner}
        if new_owner in self.users_to_delete:
            return _("%(user)s is also being deleted") % {"user": new_owner}
        spec = self.users[new_owner]
        if spec.get("is_automation_user"):
            return _("%(user)s is an automation user") % {"user": new_owner}
        if spec.get("locked"):
            return _("%(user)s is locked") % {"user": new_owner}
        from_spec = self.users[from_user]
        if self.api.get_customer_id(spec) != self.api.get_customer_id(from_spec):
            return _("%(new_owner)s does not belong to the same customer as %(user)s") % {
                "new_owner": new_owner,
                "user": from_user,
            }
        if self.customer_site_handover.keeps_files_on_customer_sites(
            spec
        ) != self.customer_site_handover.keeps_files_on_customer_sites(from_spec):
            return _(
                "the customer is set explicitly for only one of %(new_owner)s and %(user)s. Set it "
                "for both or for neither"
            ) % {"new_owner": new_owner, "user": from_user}
        for kind in sorted(kinds):
            known = self.kinds[kind]
            if not is_user_with_publish_permissions(
                known.category, new_owner, known.type_name, self.user_permissions
            ):
                return _("%(new_owner)s is not allowed to publish %(kind)s") % {
                    "new_owner": new_owner,
                    "kind": known.title,
                }
        return None

    def _scope(self, spec: UserSpec) -> _Scope:
        return (
            self.api.get_customer_id(spec),
            self.customer_site_handover.keeps_files_on_customer_sites(spec),
        )


type _Scope = tuple[CustomerIdOrGlobal, bool]


def users_needing_new_owner_choice(
    users_to_delete: Sequence[UserId],
    users: Mapping[UserId, UserSpec],
    customer_site_handover: CustomerSiteHandover,
) -> list[UserId]:
    """Elements on the customer sites are not known here, so ask for their users, too."""
    on_customer_sites = customer_site_handover.sites_of(users_to_delete, users)
    return [
        user_id
        for user_id in users_to_delete
        if user_id in on_customer_sites or has_published_elements(user_id)
    ]


def _element_files(user_id: UserId) -> Iterator[tuple[ElementKind, Path]]:
    for name, kind in sorted(element_kinds().items()):
        yield kind, _element_file(user_id, name)


def _element_file(user_id: UserId, kind_name: str) -> Path:
    return cmk.utils.paths.profile_dir / user_id / f"user_{kind_name}.mk"


def _load(path: Path) -> dict[str, object]:
    elements = store.load_object_from_file(path, default={}, debug=False)
    return elements if isinstance(elements, dict) else {}


def _load_to_change(user_id: UserId, kind: ElementKind) -> dict[str, object]:
    """Unlike ``_load``, refuses files it can't read: writing them would drop their elements."""
    path = _element_file(user_id, kind.name)
    try:
        # debug=True keeps the original error instead of wrapping it into a generic one.
        elements = fileio.ObjectStore(path, serializer=fileio.DimSerializer()).read_obj(
            default={}, debug=True
        )
    except (OSError, SyntaxError, TypeError, ValueError) as e:
        raise UnreadableElementFileError(user_id, kind) from e
    if not isinstance(elements, dict):
        raise UnreadableElementFileError(user_id, kind)
    return elements


def _only_published(elements: Mapping[str, object]) -> dict[str, dict[str, object]]:
    return {name: item for name, item in elements.items() if is_published(item)}


def _title(name: str, item: dict[str, object]) -> str:
    return str(item.get("title") or name)
