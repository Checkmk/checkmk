#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Migration of NagVis maps into Checkmk Maps, on update and by ``cmk-migrate-maps``.

See "Update from NagVis" in ``packages/cmk-maps/docs/arch-comp-maps.rst``. The maps that
were migrated are recorded in ``var/maps/nagvis_maps_migration.mk``; a later run only
looks at maps not recorded there, unless forced. A map that could not be migrated is
not recorded, so every update tries it again.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path

from cmk.ccc import store
from cmk.gui.config import active_config, default_authorized_builtin_role_ids
from cmk.gui.permissions import permission_registry
from cmk.gui.role_types import UserRoleBase
from cmk.gui.type_defs import VisualPublic
from cmk.gui.userdb import load_users, UserRolesConfigFile
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.groups_io import load_contact_group_information
from cmk.maps.gui._cfg_import import map_name_from_filename
from cmk.maps.gui.nagvis_geo import GeoFiles
from cmk.maps.gui.nagvis_maps import (
    copy_nagvis_background,
    nagvis_maps_dir,
    NagVisConfig,
    read_nagvis_config,
    read_nagvis_geo_files,
    read_nagvis_map,
    RotationPool,
    ShapeCopies,
)
from cmk.maps.gui.pagetype import MapPage
from cmk.maps.gui.type_defs import map_config_from_spec, MapConfig
from cmk.maps.migration._admin_maps import (
    admin_maps,
    AdminMaps,
    base_role,
    follow_renames,
    migration_owner,
    next_sort_order,
    set_map_permission,
    SITE_ADMIN,
    stored_sort_order,
)
from cmk.maps.rest_api.utils import map_from_spec, spec_from_map
from cmk.maps.shared.validators import is_valid_map_name
from cmk.utils import paths
from cmk.utils.log import VERBOSE


def _record_path() -> Path:
    return paths.omd_root / "var" / "maps" / "nagvis_maps_migration.mk"


# For editing and for deleting: the NagVis permissions to do it to some or every
# map, and the permission of Maps to do it to another user's map.
_CHANGE_PERMISSIONS = (
    (("nagvis.*_*_*", "nagvis.Map_edit_*", "nagvis.Map_edit"), "general.edit_foreign_map"),
    (("nagvis.*_*_*", "nagvis.Map_delete_*", "nagvis.Map_delete"), "general.delete_foreign_map"),
)


@dataclass(frozen=True)
class _NagVisAccess:
    """Who could see and change NagVis maps, by role."""

    # ``nagvis.*_*_*`` or ``nagvis.Map_view_*``: every map.
    sees_all: frozenset[str]
    # ``nagvis.Map_view`` only: the maps a contact group of the user lists.
    by_group: frozenset[str]
    # Of these, the roles that may not see a published map in Maps at all.
    without_maps: frozenset[str]
    # The maps each contact group lists, by NagVis name.
    group_maps: Mapping[str, frozenset[str]]
    # The roles that could edit or delete NagVis maps, but may not do the same to
    # the maps of another user in Maps.
    changes_without_maps: frozenset[str]


def _nagvis_access() -> _NagVisAccess:
    roles = UserRolesConfigFile().load_for_reading()
    permissions = UserPermissions(roles, permission_registry, {}, [])

    def may(role_id: str, permission: str) -> bool:
        return permissions.may_with_roles([role_id], permission)

    sees_all = frozenset(
        role_id
        for role_id in roles
        if may(role_id, "nagvis.*_*_*") or may(role_id, "nagvis.Map_view_*")
    )
    by_group = frozenset(
        role_id for role_id in roles if role_id not in sees_all and may(role_id, "nagvis.Map_view")
    )
    return _NagVisAccess(
        sees_all=sees_all,
        by_group=by_group,
        without_maps=frozenset(
            role_id
            for role_id in sees_all | by_group
            if not (may(role_id, "maps.use") and may(role_id, "general.see_user_map"))
        ),
        group_maps={
            group_id: frozenset(str(name) for name in group.get("nagvis_maps", []))
            for group_id, group in load_contact_group_information().items()
        },
        changes_without_maps=frozenset(
            role_id
            for role_id in roles
            if any(
                any(may(role_id, permission) for permission in nagvis) and not may(role_id, foreign)
                for nagvis, foreign in _CHANGE_PERMISSIONS
            )
        ),
    )


def _map_access(
    nagvis_name: str, access: _NagVisAccess
) -> tuple[VisualPublic, frozenset[str], str | None]:
    """How to publish the map, and the roles to let see it, for the users who saw it.

    Maps lets a user see a map by a role *and* a contact group, never by either. A map
    NagVis showed to some roles by themselves and to others by a contact group is
    published to the groups, so it never reaches more users than in NagVis.
    """
    groups = sorted(group for group, names in access.group_maps.items() if nagvis_name in names)
    if not groups or not access.by_group:
        return True, access.sees_all, None
    public: VisualPublic = ("contact_groups", groups)
    if not access.sees_all:
        return public, access.by_group, None
    return (
        public,
        access.sees_all | access.by_group,
        (
            f"Users of the role(s) {', '.join(sorted(access.sees_all))} saw it in NagVis "
            "like every NagVis map. In Maps they see it only as members of the contact "
            f"group(s) {', '.join(groups)}, which it is published to."
        ),
    )


def _grant_map_visibility(
    roles: Mapping[str, UserRoleBase], seeing: Mapping[str, frozenset[str] | None]
) -> bool:
    changed = False
    for role_id, role in roles.items():
        default = base_role(role_id, role) in default_authorized_builtin_role_ids
        for name, role_ids in seeing.items():
            sees = default if role_ids is None else role_id in role_ids
            changed |= set_map_permission(role_id, role, name, sees)
    return changed


@dataclass
class _Migrated:
    # The Maps name each migrated map got, by NagVis name.
    names: dict[str, str] = field(default_factory=dict)
    # The roles to let see each map, by Maps name. ``None`` for a private map: its
    # permission keeps its default, without an entry left from an earlier map.
    seeing: dict[str, frozenset[str] | None] = field(default_factory=dict)
    shapes: ShapeCopies = field(default_factory=ShapeCopies)


def _pools_out_of_order(
    pools: Mapping[str, RotationPool], sort_orders: Mapping[str, int]
) -> dict[str, list[str]]:
    """The pools Maps rotates in another order than NagVis, each with the NagVis names
    of its maps in the order Maps rotates them in, by the stored sort order of each
    migrated map, by NagVis name."""
    out_of_order = {}
    for pool, spec in sorted(pools.items()):
        if not is_valid_map_name(pool):
            continue
        listed = [name for name in spec.maps if name in sort_orders]
        rotating = sorted(listed, key=sort_orders.__getitem__)
        if rotating != listed:
            out_of_order[pool] = rotating
    return out_of_order


def _sort_order(nagvis_name: str, rotation_order: Mapping[str, int], start: int) -> int:
    """Where a newly migrated map goes in the admin's map list: from ``start`` on, the
    maps of the rotation pools first, in the order they rotate in, then the others."""
    return start + rotation_order.get(nagvis_name, len(rotation_order))


def _prepare_maps(
    files: Sequence[Path],
    maps: AdminMaps,
    earlier: Mapping[str, str],
    replace: Mapping[str, str],
    config: NagVisConfig,
    geo_files: GeoFiles,
    access: _NagVisAccess | None,
    logger: Logger,
) -> _Migrated:
    """Add each NagVis map to the admin's maps.

    ``earlier`` holds the name each map of an earlier run still has, by NagVis name;
    links follow those names too. A map in ``replace`` takes the place of the
    admin's map of the name given there, its position in the map list included.
    A map that failed is left for the next run. Without ``access`` the maps stay
    private to the admin.
    """
    migrated = _Migrated()
    pages: dict[str, MapConfig] = {}
    start = next_sort_order(maps.own.values())
    for path in files:
        nagvis_name = path.stem
        # NagVis allows more characters in a map name, a dot for one.
        valid_name = map_name_from_filename(path.name)
        replacing = replace.get(nagvis_name)
        name = replacing or maps.taken.target(valid_name)
        try:
            map_cfg, warnings = read_nagvis_map(path, name, config, geo_files)
            map_cfg["sort_order"] = (
                stored_sort_order(maps.own[replacing])
                if replacing
                else _sort_order(nagvis_name, config.rotation_order, start)
            )
            # Checked first, so a map that fails copies no background on every update.
            map_from_spec(dict(map_cfg))
            shape_names, shape_warnings = migrated.shapes.plan(map_cfg)
            warnings += shape_warnings
            warnings += copy_nagvis_background(map_cfg, maps.admin)
            # Validated through the REST model, so a migrated map can never crash the
            # REST show/list serialisation.
            spec = spec_from_map(map_from_spec(dict(map_cfg)))
        except Exception as exc:
            logger.warning(
                "Could not migrate NagVis map %(file)s: %(error)s. %(next)s",
                {
                    "file": path.relative_to(paths.omd_root),
                    "error": exc,
                    "next": (
                        f"Its earlier migration {name!r} is kept."
                        if replacing
                        else "Every update tries again until the file is fixed or removed."
                    ),
                },
            )
            maps.discard_backgrounds(name)
            continue
        public: VisualPublic = False
        migrated.seeing[name] = None
        if access is not None:
            public, migrated.seeing[name], access_warning = _map_access(nagvis_name, access)
            if access_warning:
                warnings.append(access_warning)
        pages[name] = map_config_from_spec(maps.admin, name, spec, public=public)
        maps.own[name] = MapPage(pages[name]).serialize()
        migrated.names[nagvis_name] = name
        migrated.shapes.used |= shape_names
        if valid_name != nagvis_name:
            warnings.append(
                f"Its name becomes {valid_name!r}, as a map name takes only letters, digits, "
                "underscores and hyphens."
            )
        if name != valid_name and not replacing:
            warnings.append(f"It is migrated as {name!r}: a map of that name already exists.")
        for warning in warnings:
            logger.warning(
                "NagVis map %(map)r: %(warning)s", {"map": nagvis_name, "warning": warning}
            )
        logger.log(
            VERBOSE,
            "Prepared NagVis map %(name)r for %(admin)s.",
            {"name": name, "admin": maps.admin},
        )
    follow_renames(maps, pages, {**earlier, **migrated.names})
    return migrated


@dataclass(frozen=True)
class NagVisMigration:
    # The NagVis names of the maps the run stored.
    migrated: Sequence[str]
    # Whether every map of the run was migrated, none failed or unknown.
    complete: bool


def migrate_nagvis_maps(
    logger: Logger, *, only: Collection[str] = (), force: bool = False
) -> NagVisMigration:
    """Migrate the NagVis maps not recorded yet.

    ``only`` limits the run to these NagVis maps. With ``force`` the recorded ones are
    migrated again, and a map the admin still has from an earlier run is replaced,
    also if it was changed in Maps since; any other map keeps its name.
    """
    sources = {path.stem: path for path in sorted(nagvis_maps_dir().glob("*.cfg"))}
    unknown = sorted(set(only) - sources.keys())
    for nagvis_name in unknown:
        logger.error("There is no NagVis map %(map)r.", {"map": nagvis_name})
    files = [path for nagvis_name, path in sources.items() if not only or nagvis_name in only]
    record = store.load_object_from_file(_record_path(), default={}, debug=False)
    outcomes: dict[str, str] = record.get("maps", {})
    # The admin and the name each map was last stored as, by NagVis name.
    migrated_as: dict[str, tuple[str, str]] = record.get("migrated_as", {})
    if not force:
        for path in files:
            if path.stem in only and path.stem in outcomes:
                logger.info(
                    "NagVis map %(map)r is recorded as %(outcome)s and left untouched.",
                    {"map": path.stem, "outcome": outcomes[path.stem]},
                )
        files = [path for path in files if path.stem not in outcomes]
    if not files:
        return NagVisMigration((), complete=not unknown)

    admin = migration_owner(load_users())
    if admin is None:
        logger.warning(
            "Cannot migrate %(count)d NagVis map(s): no user with the admin role "
            "found. They are migrated once an admin exists.",
            {"count": len(files)},
        )
        return NagVisMigration((), complete=False)

    def save_record(outcomes: Mapping[str, str], pending: Mapping[str, str]) -> None:
        migrated_as.update((source, (admin, name)) for source, name in pending.items())
        store.save_object_to_file(
            _record_path(), {"maps": outcomes, "pending": pending, "migrated_as": migrated_as}
        )

    config = read_nagvis_config(active_config.sites)
    access = _nagvis_access() if config.checkmk_permissions else None
    with admin_maps(admin, record.get("pending", {}), outcomes, save_record) as maps:
        if not force:
            files = [path for path in files if path.stem not in outcomes]
        earlier = {
            source: name
            for source, (owner, name) in migrated_as.items()
            if owner == admin and outcomes.get(source) == "migrated" and name in maps.own
        }
        migrated = _prepare_maps(
            files,
            maps,
            earlier,
            earlier if force else {},
            config,
            read_nagvis_geo_files(),
            access,
            logger,
        )
        out_of_order = _pools_out_of_order(
            config.pools,
            {
                nagvis_name: stored_sort_order(maps.own[name])
                for nagvis_name, name in {**earlier, **migrated.names}.items()
            },
        )
        shape_warnings = maps.store(
            migrated.names,
            lambda roles: _grant_map_visibility(roles, migrated.seeing),
            migrated.shapes,
        )

    for warning in shape_warnings:
        logger.warning(warning)
    result = NagVisMigration(
        tuple(migrated.names),
        complete=not unknown and all(path.stem in migrated.names for path in files),
    )
    if not migrated.names:
        return result
    logger.info(
        "Migrated %(count)d NagVis map(s) to %(admin)s.",
        {"count": len(migrated.names), "admin": admin},
    )
    if admin != SITE_ADMIN:
        logger.warning(
            "The migrated NagVis maps belong to %(admin)s, as there is no admin "
            "%(site_admin)s. Deleting %(admin)s removes these maps.",
            {"admin": admin, "site_admin": SITE_ADMIN},
        )
    if access is None:
        logger.warning(
            "NagVis does not use the Checkmk roles and contact groups for access on "
            "this site. The migrated maps are visible only to %(admin)s; publish them "
            "in Maps as needed.",
            {"admin": admin},
        )
    elif lacking := sorted(
        role_id
        for role_id in access.without_maps
        if any(seeing and role_id in seeing for seeing in migrated.seeing.values())
    ):
        logger.warning(
            "The role(s) %(roles)s could see NagVis maps, but lack the permission "
            "'Use Checkmk Maps' or 'See user maps' and do not see them in Maps.",
            {"roles": ", ".join(lacking)},
        )
    if access is not None and (
        changing := sorted(
            role_id
            for role_id in access.changes_without_maps
            if any(seeing and role_id in seeing for seeing in migrated.seeing.values())
        )
    ):
        logger.warning(
            "These roles could edit or delete NagVis maps, but cannot change the migrated "
            "maps, which belong to %(admin)s: %(roles)s. The permissions 'Edit foreign "
            "maps' and 'Delete foreign maps' would let them change the maps of every "
            "user, not only those NagVis let them change.",
            {"roles": ", ".join(changing), "admin": admin},
        )
    for pool, spec in sorted(config.pools.items()):
        if migrated.names.keys().isdisjoint(spec.maps):
            continue
        if spec.urls:
            logger.warning(
                "The NagVis rotation pool %(pool)r also shows %(urls)s. Maps rotates "
                "only through maps and leaves these out.",
                {"pool": pool, "urls": ", ".join(spec.urls)},
            )
        if pool in out_of_order:
            logger.warning(
                "Maps rotates the NagVis rotation pool %(pool)r in the order of the map "
                "list, which differs from its order in NagVis: %(maps)s.",
                {"pool": pool, "maps": ", ".join(out_of_order[pool])},
            )
    return result
