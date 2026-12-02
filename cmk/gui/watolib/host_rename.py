#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import auto, StrEnum
from typing import Any, override

from pydantic import BaseModel

import cmk.utils.paths
from cmk.ccc import fileio, store, version
from cmk.ccc.hostaddress import HostName
from cmk.ccc.plugin_registry import Registry
from cmk.ccc.site import omd_site, SiteId
from cmk.ccc.version import edition_supports_nagvis
from cmk.events.notify_types import EventRule
from cmk.gui import userdb
from cmk.gui.background_job.job import BackgroundJob, BackgroundProcessInterface
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import Request, request
from cmk.gui.i18n import _, _l
from cmk.gui.logged_in import user
from cmk.gui.type_defs import CustomHostAttrSpec, CustomUserAttrSpec
from cmk.gui.user_connection_config_types import UserConnectionConfig
from cmk.gui.user_sites import activation_sites
from cmk.gui.userdb import get_user_attributes
from cmk.gui.utils.roles import UserPermissionSerializableConfig
from cmk.gui.watolib import bakery
from cmk.gui.watolib.agent_registration import uuid_links_locked
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.automations import (
    make_automation_config,
)
from cmk.gui.watolib.config_domain_name import CORE
from cmk.gui.watolib.pending_changes import (
    Change,
    ChangeScope,
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.livestatus_client import SiteConfiguration, SiteConfigurations
from cmk.ruleset_matcher.tags import TagConfig, TagConfigSpec
from cmk.utils.agent_registration import UUIDLinkManager
from cmk.utils.automation_config import LocalAutomationConfig
from cmk.utils.object_diff import make_diff_text
from cmk.web.utils.urls import makeuri

from .audit_log import log_audit
from .automation_commands import AutomationCommand
from .automations import AnnotatedHostName, do_remote_automation
from .check_mk_automations import rename_hosts
from .host_relations_export import export_host_relations_of_central_site
from .hosts_and_folders import (
    call_hook_hosts_changed,
    Folder,
    FolderTree,
    Host,
    HostsAndFoldersConfig,
    rename_host_in_list,
)
from .notifications import NotificationRuleConfigFile
from .rulesets import FolderRulesets, Rule


class RenamePhase(StrEnum):
    SETUP = auto()
    POST_CMK_BASE = auto()


@dataclass(frozen=True)
class RenameHostHook:
    phase: RenamePhase
    title: str
    func: Callable[[HostName, HostName], list[str]]


class RenameHostHookRegistry(Registry[RenameHostHook]):
    @override
    def plugin_name(self, instance: RenameHostHook) -> str:
        return instance.title

    def hooks_by_phase(self, phase: RenamePhase) -> list[RenameHostHook]:
        return [h for h in self.values() if h.phase == phase]


rename_host_hook_registry = RenameHostHookRegistry()


@dataclass(frozen=True)
class RenameHostInRuleValue:
    ruleset_name: str
    func: Callable[[HostName, HostName, Rule], bool]  # returns true on change


class RenameHostInRuleValueRegistry(Registry[RenameHostInRuleValue]):
    @override
    def plugin_name(self, instance: RenameHostInRuleValue) -> str:
        return instance.ruleset_name


rename_host_in_rule_value_registry = RenameHostInRuleValueRegistry()


def perform_rename_hosts(
    tree: FolderTree,
    renamings: Iterable[tuple[Folder, HostName, HostName]],
    job_interface: BackgroundProcessInterface,
    *,
    custom_user_attributes: Sequence[CustomUserAttrSpec],
    user_connections: Sequence[UserConnectionConfig],
    site_configs: Mapping[SiteId, SiteConfiguration],
    pending_changes: PendingChanges,
    pprint_value: bool,
    use_git: bool,
    debug: bool,
) -> tuple[dict[str, int], list[tuple[HostName, MKAuthException]]]:
    def update_interface(message: str) -> None:
        job_interface.send_progress_update(message)

    actions: list[str] = []

    # 1. Fix Setup configuration itself ----------------
    auth_problems = []
    successful_renamings = []
    update_interface(_("Renaming Setup configuration..."))

    setup_actions: dict[tuple[Folder, HostName, HostName], list[str]] = {}
    for renaming in renamings:
        folder, oldname, newname = renaming
        try:
            update_interface(_("Renaming host(s) in folders..."))
            setup_actions[renaming] = _rename_host_in_folder(
                tree,
                folder,
                oldname,
                newname,
                pprint_value=pprint_value,
                pending_changes=pending_changes,
            )
        except MKAuthException as e:
            auth_problems.append((oldname, e))

    # Precompute cluster host list for node renaming due to expensive
    # FolderTree.all_hosts() call. This currently also needs to be done after the
    # host renaming as the folder_tree cache_invalidation still misses some caches.
    hosts_by_name = tree.all_hosts()
    all_hosts = list(hosts_by_name.values())
    cluster_hosts = [host for host in all_hosts if host.is_cluster()]
    relation_hosts = [host for host in all_hosts if host.attributes.get("relations")]

    for renaming, this_host_actions in setup_actions.items():
        folder, oldname, newname = renaming
        try:
            update_interface(_("Renaming host(s) in cluster nodes..."))
            this_host_actions.extend(
                _rename_host_as_cluster_node(
                    cluster_hosts,
                    oldname,
                    newname,
                    pprint_value=pprint_value,
                    pending_changes=pending_changes,
                )
            )
            update_interface(_("Renaming host(s) in parents..."))
            this_host_actions.extend(
                _rename_parents(
                    tree,
                    oldname,
                    newname,
                    pprint_value=pprint_value,
                    pending_changes=pending_changes,
                )
            )
            update_interface(_("Renaming host(s) in relations..."))
            this_host_actions.extend(
                _rename_host_in_relations(
                    relation_hosts,
                    oldname,
                    newname,
                    pprint_value=pprint_value,
                    pending_changes=pending_changes,
                )
            )
            update_interface(_("Renaming host(s) in rule sets..."))
            this_host_actions.extend(
                _rename_host_in_rulesets(
                    tree,
                    oldname,
                    newname,
                    pending_changes=pending_changes,
                    use_git=use_git,
                    pprint_value=pprint_value,
                    debug=debug,
                )
            )

            for hook in rename_host_hook_registry.hooks_by_phase(RenamePhase.SETUP):
                update_interface(_("Renaming host(s) in %(title)s...") % {"title": hook.title})
                actions += hook.func(oldname, newname)

            actions += this_host_actions
            successful_renamings.append((folder, oldname, newname))
        except MKAuthException as e:
            auth_problems.append((oldname, e))

    # The core of this site is restarted below without an activation, which is what exports the
    # relations otherwise (a remote site gets them with the sync of its automation call). The
    # hosts of the walk above are the ones the passes above rewrote.
    export_host_relations_of_central_site(
        lambda: hosts_by_name, SiteConfigurations(dict(site_configs)), debug=debug
    )

    # 2. Checkmk stuff ------------------------------------------------
    update_interface(_("Renaming host(s) in base configuration, rrd, history files, etc."))
    update_interface(_("This might take some time and involves a core restart..."))
    renamings_by_site = group_renamings_by_site(successful_renamings)
    action_counts = _rename_hosts_in_check_mk(
        renamings_by_site,
        site_configs=site_configs,
        pending_changes=pending_changes,
        use_git=use_git,
        debug=debug,
    )

    # 3. Notification settings ----------------------------------------------
    # Notification rules - both global and users' ones
    update_interface(_("Renaming host(s) in notification rules..."))
    for folder, oldname, newname in successful_renamings:
        actions += _rename_host_in_event_rules(
            oldname,
            newname,
            custom_user_attributes,
            user_connections,
            pprint_value=pprint_value,
        )
        actions += _rename_host_in_multisite(oldname, newname)

    # 4. Trigger updates in decoupled (e.g. edition specific) features
    for hook in rename_host_hook_registry.hooks_by_phase(RenamePhase.POST_CMK_BASE):
        update_interface(_("Renaming host(s) in %(title)s...") % {"title": hook.title})
        actions += hook.func(oldname, newname)

    # 5. Update UUID links
    update_interface(_("Renaming host(s): Update UUID links..."))
    actions += _rename_host_in_uuid_link_manager(renamings_by_site, site_configs, debug=debug)

    for action in actions:
        action_counts.setdefault(action, 0)
        action_counts[action] += 1

    update_interface(_("Calling final hooks"))
    call_hook_hosts_changed(tree.root_folder())

    return action_counts, auth_problems


def _rename_host_in_folder(
    tree: FolderTree,
    folder: Folder,
    oldname: HostName,
    newname: HostName,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> list[str]:
    folder.rename_host(
        oldname,
        newname,
        pprint_value=pprint_value,
        pending_changes=pending_changes,
        acting_user=user,
    )
    tree.invalidate_caches()
    return ["folder"]


def _rename_host_as_cluster_node(
    cluster_hosts: list[Host],
    oldname: HostName,
    newname: HostName,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> list[str]:
    renamed_cluster_nodes = 0
    for cluster_host in cluster_hosts:
        if cluster_host.rename_cluster_node(
            oldname,
            newname,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
            acting_user=user,
        ):
            renamed_cluster_nodes += 1
    return ["cluster_nodes"] * renamed_cluster_nodes


def _rename_parents(
    tree: FolderTree,
    oldname: HostName,
    newname: HostName,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> list[str]:
    parent_renamed: list[str]
    folder_parent_renamed: list[Folder]
    parent_renamed, folder_parent_renamed = _rename_host_in_parents(
        tree, oldname, newname, pprint_value=pprint_value, pending_changes=pending_changes
    )
    # Needed because hosts.mk in folders with parent as effective attribute
    # would not be updated
    for folder in folder_parent_renamed:
        folder.recursively_save_hosts(pprint_value=pprint_value, acting_user=user)

    return parent_renamed


def _rename_host_in_parents(
    tree: FolderTree,
    oldname: HostName,
    newname: HostName,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> tuple[list[str], list[Folder]]:
    folder_parent_renamed: list[Folder] = []
    parents, folder_parent_renamed = _rename_host_as_parent(
        oldname,
        newname,
        folder_parent_renamed,
        tree.root_folder(),
        pprint_value=pprint_value,
        pending_changes=pending_changes,
    )
    return ["parents"] * len(parents), folder_parent_renamed


def _rename_host_in_relations(
    relation_hosts: Sequence[Host],
    oldname: HostName,
    newname: HostName,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> list[str]:
    """Rewrite the relations naming the renamed host.

    Both halves of a relation are stored, but only one of them names the renamed host: the other
    half sits on the renamed host itself and names its counterpart, whose name did not change. So
    the pass stays the same as for parents - rewrite every link that mentions the old name.

    Each folder is written once, however many of its hosts name the renamed one: a host with many
    relations would otherwise have the same big folder written once per relation.
    """
    renamed = [
        host
        for host in relation_hosts
        if host.rename_relation(oldname, newname, pending_changes=pending_changes)
    ]
    for folder in {host.folder().path(): host.folder() for host in renamed}.values():
        folder.save_hosts(pprint_value=pprint_value, acting_user=user)
    return ["relations"] * len(renamed)


def _rename_host_in_rulesets(
    tree: FolderTree,
    oldname: HostName,
    newname: HostName,
    *,
    pending_changes: PendingChanges,
    use_git: bool,
    pprint_value: bool,
    debug: bool,
) -> list[str]:
    # Rules that explicitely name that host (no regexes)
    changed_rulesets = []

    def rename_host_in_folder_rules(folder: Folder) -> None:
        rulesets = FolderRulesets.load_folder_rulesets(folder)

        changed_folder_rulesets = []
        for varname, ruleset in rulesets.get_rulesets().items():
            rename_host_in_rule_value_hook = rename_host_in_rule_value_registry.get(varname)
            for _rule_folder, _rulenr, rule in ruleset.get_rules():
                orig_rule = rule.clone(preserve_id=True)
                changed_rule = False
                if rule.replace_explicit_host_condition(oldname, newname):
                    changed_rule = True
                if rename_host_in_rule_value_hook and rename_host_in_rule_value_hook.func(
                    oldname, newname, rule
                ):
                    changed_rule = True

                if changed_rule:
                    changed_folder_rulesets.append(varname)

                    log_audit(
                        action="edit-rule",
                        message=f'Renamed host condition from "{oldname}" to "{newname}"',
                        user_id=user.id,
                        use_git=use_git,
                        diff_text=make_diff_text(orig_rule.to_log(), rule.to_log()),
                        object_ref=rule.object_ref(),
                    )

        if changed_folder_rulesets:
            pending_changes.add(
                Change(
                    action_name="edit-ruleset",
                    text=_l("Renamed host in %(count)d rule sets of folder %(folder)s")
                    % {"count": len(changed_folder_rulesets), "folder": folder.title()},
                    object_ref=folder.object_ref(),
                    domains=[CORE],
                ),
                ChangeScope.sites(folder.all_site_ids()),
            )
            rulesets.save_folder(pprint_value=pprint_value, debug=debug)

        changed_rulesets.extend(changed_folder_rulesets)

        for subfolder in folder.subfolders():
            rename_host_in_folder_rules(subfolder)

    rename_host_in_folder_rules(tree.root_folder())
    if changed_rulesets:
        actions = []
        unique = set(changed_rulesets)
        for varname in unique:
            actions += ["wato_rules"] * changed_rulesets.count(varname)
        return actions
    return []


def _rename_hosts_in_check_mk(
    renamings_by_site: Mapping[SiteId, Sequence[tuple[HostName, HostName]]],
    *,
    site_configs: Mapping[SiteId, SiteConfiguration],
    pending_changes: PendingChanges,
    use_git: bool,
    debug: bool,
) -> dict[str, int]:
    action_counts: dict[str, int] = {}
    for site_id, name_pairs in renamings_by_site.items():
        message = _l("Renamed host %(hosts)s") % {
            "hosts": ", ".join([f"{oldname} into {newname}" for (oldname, newname) in name_pairs])
        }

        # Restart is done by remote automation (below), so don't do it during rename/sync
        # The sync is automatically done by the remote automation call
        pending_changes.add(
            Change(
                action_name="renamed-hosts",
                text=message,
                force_restart=False,
                prevent_discard_changes=True,
                domains=[CORE],
            ),
            ChangeScope.sites([site_id]),
        )

        new_counts = rename_hosts(
            make_automation_config(site_configs[site_id]),
            name_pairs,
            debug=debug,
        ).action_counts

        _merge_action_counts(action_counts, new_counts)

    bakery.try_bake_agents_on_activation(call_site="Host rename", use_git=use_git, debug=debug)

    return action_counts


def _rename_host_in_event_rules(
    oldname: HostName,
    newname: HostName,
    custom_user_attributes: Sequence[CustomUserAttrSpec],
    user_connections: Sequence[UserConnectionConfig],
    *,
    pprint_value: bool,
) -> list[str]:
    actions = []

    users = userdb.load_users(lock=True)
    changed_users = []
    for user_ in users.values():
        if (unrules := user_.get("notification_rules")) and (
            num_changed := rename_in_event_rules(unrules, oldname, newname)
        ):
            actions += ["notify_user"] * num_changed
            changed_users.append(user_["user_id"])

    nrules = NotificationRuleConfigFile().load_for_modification()
    if num_changed := rename_in_event_rules(nrules, oldname, newname):
        actions += ["notify_global"] * num_changed
        NotificationRuleConfigFile().save(nrules, pprint_value)

    if changed_users:
        userdb.save_users(
            users,
            get_user_attributes(custom_user_attributes),
            user_connections,
            now=datetime.now(),
            pprint_value=pprint_value,
            call_users_saved_hook=True,
            changed_users=changed_users,
        )

    return actions


def rename_in_event_rules(
    rules: list[dict[str, Any]] | list[EventRule], oldname: HostName, newname: HostName
) -> int:
    num_changed = 0
    for rule in rules:
        if rule.get("match_hosts") and rename_host_in_list(rule["match_hosts"], oldname, newname):
            num_changed += 1
        if rule.get("match_exclude_hosts") and rename_host_in_list(
            rule["match_exclude_hosts"], oldname, newname
        ):
            num_changed += 1
    return num_changed


def _rename_host_in_multisite(oldname: HostName, newname: HostName) -> list[str]:
    # State of Multisite ---------------------------------------
    # Favorites of users and maybe other settings. We simply walk through
    # all directories rather then through the user database. That way we
    # are sure that also currently non-existant users are being found and
    # also only users that really have a profile.
    users_changed = 0
    total_changed = 0
    for profile_path in cmk.utils.paths.profile_dir.iterdir():
        if not profile_path.is_dir():
            continue

        favpath = profile_path / "favorites.mk"
        num_changed = 0
        favorites = store.load_object_from_file(favpath, default=[], lock=True, debug=False)
        for nr, entry in enumerate(favorites):
            if entry == oldname:
                favorites[nr] = newname
                num_changed += 1
            elif entry.startswith(oldname + ";"):
                favorites[nr] = newname + ";" + entry.split(";")[1]
                num_changed += 1

        if num_changed:
            store.save_object_to_file(favpath, favorites)
            users_changed += 1
            total_changed += num_changed
        fileio.release_lock(favpath)

    if users_changed:
        return ["favorites"] * total_changed
    return []


def _rename_host_as_parent(
    oldname: HostName,
    newname: HostName,
    folder_parent_renamed: list[Folder],
    in_folder: Folder,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> tuple[list[HostName | str], list[Folder]]:
    parents: list[HostName | str] = []
    for somehost in in_folder.hosts().values():
        if "parents" in somehost.attributes and somehost.rename_parent(
            oldname,
            newname,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
            acting_user=user,
        ):
            parents.append(somehost.name())

    if "parents" in in_folder.attributes and in_folder.rename_parent(
        oldname,
        newname,
        pprint_value=pprint_value,
        pending_changes=pending_changes,
        acting_user=user,
    ):
        if in_folder not in folder_parent_renamed:
            folder_parent_renamed.append(in_folder)
        parents.append(in_folder.name())

    for subfolder in in_folder.subfolders():
        subfolder_parents, folder_parent_renamed = _rename_host_as_parent(
            oldname,
            newname,
            folder_parent_renamed,
            subfolder,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
        )
        parents += subfolder_parents

    return parents, folder_parent_renamed


def _merge_action_counts(action_counts: dict[str, int], new_counts: Mapping[str, int]) -> None:
    for key, count in new_counts.items():
        action_counts.setdefault(key, 0)
        action_counts[key] += count


def group_renamings_by_site(
    renamings: Iterable[tuple[Folder, HostName, HostName]],
) -> dict[SiteId, list[tuple[HostName, HostName]]]:
    renamings_per_site: dict[SiteId, list[tuple[HostName, HostName]]] = {}
    for folder, oldname, newname in renamings:
        if not (host := folder.host(newname)):  # already renamed here!
            continue
        site_id = host.site_id()
        renamings_per_site.setdefault(site_id, []).append((oldname, newname))
    return renamings_per_site


def _rename_host_in_uuid_link_manager(
    renamings_by_site: Mapping[SiteId, Sequence[tuple[HostName, HostName]]],
    site_configs: Mapping[SiteId, SiteConfiguration],
    *,
    debug: bool,
) -> list[str]:
    n_relinked = 0
    for site_id, renamings in renamings_by_site.items():
        automation_config = make_automation_config(site_configs[site_id])
        if isinstance(automation_config, LocalAutomationConfig):
            n_relinked += len(_rename_uuid_links(renamings))
        else:
            n_relinked += int(
                str(
                    do_remote_automation(
                        automation_config,
                        "rename-hosts-uuid-link",
                        [
                            (
                                "renamings",
                                json.dumps(renamings),
                            )
                        ],
                        debug=debug,
                    )
                )
            )
    return ["uuid_link"] * n_relinked


def _rename_uuid_links(
    renamings: Iterable[tuple[HostName, HostName]],
) -> list[tuple[HostName, HostName]]:
    with uuid_links_locked():
        return UUIDLinkManager(
            received_outputs_dir=cmk.utils.paths.received_outputs_dir,
            data_source_dir=cmk.utils.paths.data_source_push_agent_dir,
            r4r_discoverable_dir=cmk.utils.paths.r4r_discoverable_dir,
            uuid_lookup_dir=cmk.utils.paths.uuid_lookup_dir,
            registrations_dir=cmk.utils.paths.registrations_dir,
        ).rename(renamings)


class _RenameHostsUUIDLinkRequest(BaseModel):
    renamings: Sequence[tuple[AnnotatedHostName, AnnotatedHostName]]


class AutomationRenameHostsUUIDLink(AutomationCommand[_RenameHostsUUIDLinkRequest]):
    @override
    def command_name(self) -> str:
        return "rename-hosts-uuid-link"

    @override
    def execute(self, api_request: _RenameHostsUUIDLinkRequest) -> int:
        return len(_rename_uuid_links(api_request.renamings))

    @override
    def get_request(self, config: Config, request: Request) -> _RenameHostsUUIDLinkRequest:
        return _RenameHostsUUIDLinkRequest(renamings=json.loads(request.get_request()["renamings"]))


class RenameHostsBackgroundJob(BackgroundJob):
    job_prefix = "rename-hosts"

    @classmethod
    @override
    def gui_title(cls) -> str:
        return _("Host renaming")

    @classmethod
    def status_checks(cls) -> tuple[bool, bool]:
        instance = cls.__new__(cls)
        super(RenameHostsBackgroundJob, instance).__init__(instance.job_prefix)
        return instance.exists(), instance.is_active()

    def __init__(self) -> None:
        super().__init__(self.job_prefix)

    @override
    def _back_url(self) -> str:
        return makeuri(request, [])


class RenameHostBackgroundJob(RenameHostsBackgroundJob):
    def __init__(self, host: Host) -> None:
        super().__init__()
        self._host = host

    @override
    def _back_url(self) -> str:
        return self._host.folder().url()


class RenameHostsJobArgs(BaseModel, frozen=True):
    renamings: Sequence[tuple[str, AnnotatedHostName, AnnotatedHostName]]
    pprint_value: bool
    use_git: bool
    debug: bool
    site_configs: Mapping[SiteId, SiteConfiguration]
    custom_user_attributes: Sequence[CustomUserAttrSpec]
    user_connections: Sequence[UserConnectionConfig]
    user_permission_config: UserPermissionSerializableConfig
    wato_hide_folders_without_read_permissions: bool
    wato_host_attrs: Sequence[CustomHostAttrSpec]
    tags: TagConfigSpec


def rename_hosts_job_entry_point(
    job_interface: BackgroundProcessInterface,
    args: RenameHostsJobArgs,
) -> None:
    from cmk.gui.i18n import ungettext  # ruff: ignore[import-outside-top-level]
    from cmk.gui.permissions import all_permissions  # ruff: ignore[import-outside-top-level]
    from cmk.gui.utils.roles import UserPermissions  # ruff: ignore[import-outside-top-level]
    from cmk.gui.watolib.activate_changes import ActivateChanges  # ruff: ignore[import-outside-top-level]

    with job_interface.gui_context(
        UserPermissions.from_serialized_config(
            args.user_permission_config,
            all_permissions(),
        )
    ):
        # The job acts on the configuration of the request that started it, so the tree is built
        # from the values that request put into the job arguments.
        tree = FolderTree(
            config=HostsAndFoldersConfig(
                wato_hide_folders_without_read_permissions=args.wato_hide_folders_without_read_permissions,
                wato_host_attrs=args.wato_host_attrs,
                tags=TagConfig.from_config(args.tags),
                sites=dict(args.site_configs),
            )
        )
        renamings = _renamings_from_job_args(tree, args.renamings)

        actions, auth_problems = _rename_hosts(
            tree,
            renamings,
            job_interface,
            custom_user_attributes=args.custom_user_attributes,
            user_connections=args.user_connections,
            site_configs=args.site_configs,
            pending_changes=PendingChanges(
                activation_sites=activation_sites(SiteConfigurations(dict(args.site_configs))),
                local_site=omd_site(),
                acting_user=user.id,
                store=PendingChangesStore(),
                hooks=(
                    make_audit_log_change_hook(use_git=args.use_git),
                    index_update_change_hook,
                ),
            ),
            pprint_value=args.pprint_value,
            use_git=args.use_git,
            debug=args.debug,
        )  # Already activates the changes!

        for site_id in group_renamings_by_site(renamings):
            ActivateChanges.confirm_site_changes(site_id)

        action_txt = "".join(["<li>%s</li>" % a for a in actions])
        message = _(
            "Renamed %(count)d %(host_word)s at the following places:<br><ul>%(actions)s</ul>"
        ) % {
            "count": len(renamings),
            "host_word": ungettext("host", "hosts", len(renamings)),
            "actions": action_txt,
        }
        if auth_problems:
            message += _(
                "The following hosts could not be renamed because of missing permissions: %(hosts)s"
            ) % {
                "hosts": ", ".join(
                    [f"{host_name} ({reason})" for (host_name, reason) in auth_problems]
                )
            }
        job_interface.send_result_message(message)


def _renamings_from_job_args(
    tree: FolderTree,
    rename_args: Sequence[tuple[str, HostName, HostName]],
) -> Sequence[tuple[Folder, HostName, HostName]]:
    return [
        (tree.folder(folder_path), old_name, new_name)
        for folder_path, old_name, new_name in rename_args
    ]


def _rename_hosts(
    tree: FolderTree,
    renamings: Sequence[tuple[Folder, HostName, HostName]],
    job_interface: BackgroundProcessInterface,
    *,
    custom_user_attributes: Sequence[CustomUserAttrSpec],
    user_connections: Sequence[UserConnectionConfig],
    site_configs: Mapping[SiteId, SiteConfiguration],
    pending_changes: PendingChanges,
    pprint_value: bool,
    use_git: bool,
    debug: bool,
) -> tuple[list[str], list[tuple[HostName, MKAuthException]]]:
    action_counts, auth_problems = perform_rename_hosts(
        tree,
        renamings,
        job_interface,
        custom_user_attributes=custom_user_attributes,
        user_connections=user_connections,
        site_configs=site_configs,
        pending_changes=pending_changes,
        pprint_value=pprint_value,
        use_git=use_git,
        debug=debug,
    )
    action_texts = render_renaming_actions(action_counts)
    return action_texts, auth_problems


def render_renaming_actions(action_counts: Mapping[str, int]) -> list[str]:
    action_titles = {
        "folder": _("Folder"),
        "notify_user": _("Users' notification rule"),
        "notify_global": _("Global notification rule"),
        "wato_rules": _("Host and service configuration rule"),
        "alert_rules": _("Alert handler rule"),
        "parents": _("Parent definition"),
        "relations": _("Related host definition"),
        "cluster_nodes": _("Cluster node definition"),
        "bi": _("BI rule or aggregation"),
        "favorites": _("Favorite entry of user"),
        "cache": _("Cached output of monitoring agent"),
        "counters": _("File with performance counter"),
        "agent": _("Baked host-specific agent"),
        "agent_deployment": _("Agent deployment status"),
        "piggyback-load": _("Piggyback information from other host"),
        "piggyback-pig": _("Piggyback information for other hosts"),
        "autochecks": _("Disovered services of the host"),
        "host-labels": _("Disovered host labels of the host"),
        "inventorized-host-labels": _("Host labels picked from the HW/SW inventory"),
        "logwatch": _("Log file information of logwatch plug-in"),
        "snmpwalk": _("A stored SNMP walk"),
        "rrd": _("RRD databases with metrics"),
        "rrdcached": _("RRD updates in journal of RRD Cache"),
        "pnpspool": _("Spool files of PNP4Nagios"),
        "history": _("Monitoring history entries (events and availability)"),
        "retention": _("The current monitoring state (including acknowledgments and downtimes)"),
        "inv": _("HW/SW inventory"),
        "invarch": _("HW/SW inventory history"),
        "uuid_link": _("UUID links for TLS-encrypting agent communication"),
    }

    if edition_supports_nagvis(version.edition(cmk.utils.paths.omd_root)):
        action_titles["nagvis"] = _("NagVis map")

    texts = []
    for what, count in sorted(action_counts.items()):
        if what.startswith("dnsfail-"):
            text = _(
                "<b>Warning: </b> the IP address lookup of <b>%(host)s</b> has failed. The core has been started by using the address <tt>0.0.0.0</tt> for the while. Please update your DNS or configure an IP address for the affected host."
            ) % {"host": what.split("-", 1)[1]}
        else:
            text = action_titles.get(what, what)

        if count > 1:
            text += _(" (%(count)d times)") % {"count": count}
        texts.append(text)

    return texts
