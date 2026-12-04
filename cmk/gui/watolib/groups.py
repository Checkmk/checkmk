#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

import copy
import re
from typing import Any, Literal, override

import cmk.ccc.version as cmk_version
from cmk import fields
from cmk.ccc.hostaddress import HostName
from cmk.ccc.regex import GROUP_NAME_PATTERN
from cmk.events.notify_types import EventRule
from cmk.gui import hooks
from cmk.gui.config import Config
from cmk.gui.customer import customer_api
from cmk.gui.exceptions import MKUserError
from cmk.gui.groups import AllGroupSpecs, GroupName, GroupSpec, GroupSpecs, GroupType
from cmk.gui.htmllib.generator import HTMLWriter
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _, _l
from cmk.gui.logged_in import user
from cmk.gui.userdb import load_roles
from cmk.gui.valuespec import DualListChoice
from cmk.gui.watolib.config_domain_name import CORE
from cmk.gui.watolib.global_settings import load_configuration_settings
from cmk.gui.watolib.groups_io import (
    contact_group_usage_finder_registry,
    load_contact_group_information,
    load_group_information,
    save_group_information,
)
from cmk.gui.watolib.host_attributes import (
    ABCHostAttribute,
    HOST_ATTRIBUTE_TOPIC_BASIC_SETTINGS,
    HostAttributeTopic,
    HostContactGroupSpec,
)
from cmk.gui.watolib.hosts_and_folders import (
    find_usages_of_contact_group_in_hosts_and_folders,
    FolderTree,
)
from cmk.gui.watolib.pending_changes import Change, ChangeScope, PendingChanges
from cmk.gui.watolib.rulesets import AllRulesets
from cmk.gui.watolib.timeperiods import load_timeperiods
from cmk.utils import paths
from cmk.utils.timeperiod import timeperiod_spec_alias
from cmk.web.utils.html import HTML
from cmk.web.utils.speaklater import LazyString
from cmk.web.utils.urls import makeuri_contextless

from .openapi_fields import HostContactGroup


def add_group(
    name: GroupName,
    group_type: GroupType,
    extra_info: GroupSpec,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> None:
    check_modify_group_permissions(group_type)
    all_groups = load_group_information()
    groups = all_groups.get(group_type, {})

    # Check group name
    if len(name) == 0:
        raise MKUserError("name", _("Please specify a name of the new group."))
    if " " in name:
        raise MKUserError("name", _("Sorry, spaces are not allowed in group names."))
    if not re.match(GROUP_NAME_PATTERN, name):
        raise MKUserError(
            "name",
            _("Invalid group name. Only the characters a-z, A-Z, 0-9, _, . and - are allowed."),
        )
    if name in groups:
        raise MKUserError("name", _("Sorry, there is already a group with that name"))

    scope = _group_change_scope(extra_info)
    _set_group(all_groups, group_type, name, extra_info, pprint_value)
    _add_group_change(
        scope,
        "edit-%sgroups" % group_type,
        _l("Create new %(group_type)s group %(name)s") % {"group_type": group_type, "name": name},
        pending_changes=pending_changes,
    )


def edit_group(
    name: GroupName,
    group_type: GroupType,
    extra_info: GroupSpec,
    *,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> None:
    check_modify_group_permissions(group_type)
    all_groups = load_group_information()
    groups = all_groups.get(group_type, {})

    if name not in groups:
        raise MKUserError("name", _("Unknown group: %(name)s") % {"name": name})

    old_group_backup = copy.deepcopy(groups[name])
    old_scope = _group_change_scope(old_group_backup)
    new_scope = _group_change_scope(extra_info)

    _set_group(all_groups, group_type, name, extra_info, pprint_value)
    customer = customer_api()
    if cmk_version.edition(paths.omd_root) is cmk_version.Edition.ULTIMATEMT:
        old_customer = customer.get_customer_id(old_group_backup)
        new_customer = customer.get_customer_id(extra_info)
        if old_customer != new_customer:
            _add_group_change(
                old_scope,
                "edit-%sgroups" % group_type,
                _l("Removed %(group_type)sgroup %(name)s from customer %(customer)s")
                % {
                    "group_type": group_type,
                    "name": name,
                    "customer": customer.get_customer_name_by_id(old_customer),
                },
                pending_changes=pending_changes,
            )
            _add_group_change(
                new_scope,
                "edit-%sgroups" % group_type,
                _l(
                    "Moved %(group_type)sgroup %(name)s to customer %(customer)s. Additional properties may have changed."
                )
                % {
                    "group_type": group_type,
                    "name": name,
                    "customer": customer.get_customer_name_by_id(new_customer),
                },
                pending_changes=pending_changes,
            )
        else:
            _add_group_change(
                old_scope,
                "edit-%sgroups" % group_type,
                _l("Updated properties of %(group_type)sgroup %(name)s")
                % {"group_type": group_type, "name": name},
                pending_changes=pending_changes,
            )
    else:
        _add_group_change(
            new_scope,
            "edit-%sgroups" % group_type,
            _l("Updated properties of %(group_type)s group %(name)s")
            % {"group_type": group_type, "name": name},
            pending_changes=pending_changes,
        )


class UnknownGroupException(Exception): ...


class GroupInUseException(Exception): ...


def delete_group(
    name: GroupName,
    group_type: GroupType,
    *,
    tree: FolderTree,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> None:
    check_modify_group_permissions(group_type)
    # Check if group exists
    all_groups = load_group_information()
    groups = all_groups.get(group_type, {})
    if name not in groups:
        raise UnknownGroupException(
            None,
            _("Unknown %(group_type)s group: %(name)s") % {"group_type": group_type, "name": name},
        )

    # Check if still used
    usages = find_usages_of_group(tree, name, group_type)
    if usages:
        raise GroupInUseException(
            None,
            _("Unable to delete group. It is still in use by: %(usages)s")
            % {"usages": ", ".join([e[0] for e in usages])},
        )

    # Delete group
    scope = _group_change_scope(groups.pop(name))
    save_group_information(all_groups, pprint_value)
    _add_group_change(
        scope,
        "edit-%sgroups" % group_type,
        _l("Deleted %(group_type)s group %(name)s") % {"group_type": group_type, "name": name},
        pending_changes=pending_changes,
    )


def _group_change_scope(group: GroupSpec) -> ChangeScope:
    sites = customer_api().customer_group_sites(group)
    return ChangeScope.all_activation_sites() if sites is None else ChangeScope.sites(sites)


def _add_group_change(
    scope: ChangeScope,
    action_name: str,
    text: LazyString,
    *,
    pending_changes: PendingChanges,
) -> None:
    pending_changes.add(
        Change(
            action_name=action_name,
            text=text,
            domains=[CORE],
        ),
        scope,
    )


def check_modify_group_permissions(group_type: GroupType) -> None:
    required_permissions = {
        "contact": ["wato.users"],
        "host": ["wato.groups"],
        "service": ["wato.groups"],
    }

    # Check permissions
    perms = required_permissions.get(group_type)
    if perms is None:
        raise Exception(f"invalid group type {group_type!r}")
    for permission in perms:
        user.need_permission(permission)


def _set_group(
    all_groups: AllGroupSpecs,
    group_type: GroupType,
    name: GroupName,
    extra_info: GroupSpec,
    pprint_value: bool,
) -> None:
    # Check if this alias is used elsewhere
    alias = extra_info.get("alias")
    if not alias:
        raise MKUserError("alias", "Alias is missing")

    unique, info = is_alias_used(group_type, name, alias)
    if not unique:
        assert info
        raise MKUserError("alias", info)

    all_groups.setdefault(group_type, {})
    all_groups[group_type].setdefault(name, {})
    all_groups[group_type][name] = extra_info
    save_group_information(all_groups, pprint_value)

    if group_type == "contact":
        hooks.call("contactgroups-saved", all_groups)


def find_usages_of_group(
    tree: FolderTree, name: GroupName, group_type: GroupType
) -> list[tuple[str, str]]:
    usages = []
    if group_type == "contact":
        usages = find_usages_of_contact_group(tree, name)
    elif group_type == "host":
        usages = find_usages_of_host_group(tree, name)
    elif group_type == "service":
        usages = find_usages_of_service_group(tree, name)
    return usages


def find_usages_of_contact_group(tree: FolderTree, name: GroupName) -> list[tuple[str, str]]:
    """Check if a group is currently in use and cannot be deleted
    Returns a list of occurrances.
    """
    global_config = load_configuration_settings()

    used_in = _find_usages_of_group_in_rules(
        tree, name, ["host_contactgroups", "service_contactgroups"]
    )
    used_in += find_usages_of_contact_group_in_hosts_and_folders(name, tree.root_folder())
    for finder in contact_group_usage_finder_registry.values():
        used_in += finder(name, global_config)

    return used_in


# astrein: disable=unused-private-name
def _used_in_notification_rule(name: str, rule: EventRule) -> bool:
    return name in rule.get("contact_groups", []) or name in rule.get("match_contactgroups", [])


def find_usages_of_host_group(tree: FolderTree, name: GroupName) -> list[tuple[str, str]]:
    return _find_usages_of_group_in_rules(tree, name, ["host_groups"])


def find_usages_of_service_group(tree: FolderTree, name: GroupName) -> list[tuple[str, str]]:
    return _find_usages_of_group_in_rules(tree, name, ["service_groups"])


def _find_usages_of_group_in_rules(
    tree: FolderTree, name: GroupName, varnames: list[str]
) -> list[tuple[str, str]]:
    used_in = []
    rulesets = AllRulesets.load_all_rulesets(tree)
    for varname in varnames:
        ruleset = rulesets.get(varname)
        for _folder, _rulenr, rule in ruleset.get_rules():
            if rule.value == name:
                used_in.append(
                    (
                        "{}: {}".format(_("Rule set"), ruleset.title()),
                        makeuri_contextless(
                            request,
                            [("mode", "edit_ruleset"), ("varname", varname)],
                            filename="wato.py",
                        ),
                    )
                )
    return used_in


def is_alias_used(
    my_what: GroupType | Literal["roles", "timeperiods"], my_name: GroupName, my_alias: str
) -> tuple[bool, str | None]:
    # Host / Service / Contact groups
    all_groups = load_group_information()
    for what, groups in all_groups.items():
        for gid, group in groups.items():
            if group["alias"] == my_alias and (my_what != what or my_name != gid):
                return False, _("This alias is already used in the %(what)s group %(gid)s.") % {
                    "what": what,
                    "gid": gid,
                }

    # Timeperiods
    timeperiods = load_timeperiods()
    for timeperiod_id, timeperiod_spec in timeperiods.items():
        if timeperiod_spec_alias(timeperiod_spec) == my_alias and (
            my_what != "timeperiods" or my_name != timeperiod_id
        ):
            return False, _("This alias is already used in time period %(timeperiod_id)s.") % {
                "timeperiod_id": timeperiod_id
            }

    # Roles
    roles = load_roles()
    for role_id, role_spec in roles.items():
        if role_spec.get("alias") == my_alias and (my_what != "roles" or my_name != role_id):
            return False, _("This alias is already used in the role %(role_id)s.") % {
                "role_id": role_id
            }

    return True, None


class HostAttributeContactGroups(ABCHostAttribute):
    """Attribute needed for folder permissions"""

    def __init__(self) -> None:
        ABCHostAttribute.__init__(self)
        self._contactgroups: GroupSpecs | None = None
        self._loaded_at: int | None = None

    @override
    def name(self) -> str:
        return "contactgroups"

    @override
    def title(self) -> str:
        return _("Permissions")

    @override
    def topic(self) -> HostAttributeTopic:
        return HOST_ATTRIBUTE_TOPIC_BASIC_SETTINGS

    @classmethod
    @override
    def sort_index(cls) -> int:
        return 25

    @override
    def is_show_more(self, config: Config) -> bool:
        return True

    @override
    def help(self) -> str:
        url = makeuri_contextless(
            request,
            [("mode", "edit_ruleset"), ("varname", "host_contactgroups")],
            filename="wato.py",
        )
        return _(
            "Only members of the contact groups listed here have Setup "
            "permission for the host/folder. Optionally, you can make these "
            "contact groups automatically monitor contacts. The assignment "
            "of hosts to contact groups can also be defined by "
            "<a href='%(url)s'>rules</a>."
        ) % {"url": url}

    @override
    def show_in_table(self) -> bool:
        return False

    @override
    def show_in_folder(self) -> bool:
        return True

    @override
    def default_value(self) -> HostContactGroupSpec:
        return HostContactGroupSpec(
            {
                "groups": [],
                "recurse_perms": False,
                "use": False,
                "use_for_services": False,
                "recurse_use": False,
            }
        )

    @override
    def paint(self, value: HostContactGroupSpec, hostname: HostName) -> tuple[str, str | HTML]:
        texts: list[HTML] = []
        self.load_data()
        if self._contactgroups is None:  # conditional caused by horrible API
            raise Exception("invalid contact groups")
        items = self._contactgroups.items()
        for name, cgroup in sorted(items, key=lambda x: x[1]["alias"]):
            if name in value["groups"]:
                display_name = cgroup.get("alias", name)
                texts.append(
                    HTMLWriter.render_a(
                        display_name,
                        href=makeuri_contextless(
                            request,
                            [("mode", "edit_contact_group"), ("edit", name)],
                            filename="wato.py",
                        ),
                    )
                )
        result: HTML = HTML.without_escaping(", ").join(texts)
        if texts and value["use"]:
            result += HTMLWriter.render_span(
                HTMLWriter.render_b("*"),
                title=_("These contact groups are also used in the monitoring configuration."),
            )
        return "", result

    @override
    def render_input(self, varprefix: str, value: HostContactGroupSpec) -> None:
        # If we're just editing a host, then some of the checkboxes will be missing.
        # This condition is not very clean, but there is no other way to savely determine
        # the context.
        is_host = bool(request.var("host")) or request.var("mode") == "newhost"
        is_search = varprefix == "host_search"

        # Only show contact groups I'm currently in and contact
        # groups already listed here.
        self.load_data()
        self._vs_contactgroups().render_input(varprefix + self.name(), value["groups"])

        html.hr()

        if is_host:
            html.checkbox(
                varprefix + self.name() + "_use",
                value["use"],
                label=_("Add these contact groups to the host"),
            )

        elif not is_search:
            html.checkbox(
                varprefix + self.name() + "_recurse_perms",
                value["recurse_perms"],
                label=_("Give these groups also <b>permission on all subfolders</b>"),
            )
            html.hr()
            html.checkbox(
                varprefix + self.name() + "_use",
                value["use"],
                label=_("Add these groups as <b>contacts</b> to all hosts <b>in this folder</b>"),
            )
            html.br()
            html.checkbox(
                varprefix + self.name() + "_recurse_use",
                value["recurse_use"],
                label=_(
                    "Add these groups as <b>contacts</b> to all hosts <b>in all subfolders of this folder</b>"
                ),
            )

        html.hr()
        html.help(
            _(
                "With this option contact groups that are added to hosts are always "
                "being added to services, as well. This only makes a difference if you have "
                "assigned other contact groups to services via rules in <i>Host & Service Parameters</i>. "
                "As long as you do not have any such rule a service always inherits all contact groups "
                "from its host."
            )
        )
        html.checkbox(
            varprefix + self.name() + "_use_for_services",
            value.get("use_for_services", False),
            label=(
                _("Always add host contact groups also to its services")
                if is_host
                else _(
                    "Always add these groups as <b>contacts</b> to all services <b>in all subfolders of this folder</b>"
                )
            ),
        )

    def load_data(self) -> None:
        # Make cache valid only during this HTTP request
        if self._loaded_at == id(html):
            return
        self._loaded_at = id(html)
        self._contactgroups = load_contact_group_information()

    @override
    def from_html_vars(self, varprefix: str) -> dict[str, Any]:
        self.load_data()

        cgs = self._vs_contactgroups().from_html_vars(varprefix + self.name())

        return {
            "groups": cgs,
            "recurse_perms": html.get_checkbox(varprefix + self.name() + "_recurse_perms"),
            "use": html.get_checkbox(varprefix + self.name() + "_use"),
            "use_for_services": html.get_checkbox(varprefix + self.name() + "_use_for_services"),
            "recurse_use": html.get_checkbox(varprefix + self.name() + "_recurse_use"),
        }

    @override
    def filter_matches(
        self, crit: HostContactGroupSpec, value: HostContactGroupSpec, hostname: HostName
    ) -> bool:
        # Just use the contact groups for searching
        return all(contact_group in value["groups"] for contact_group in crit["groups"])

    def _vs_contactgroups(self) -> DualListChoice:
        if self._contactgroups is None:  # conditional caused by horrible API
            raise Exception("invalid contact groups")
        cg_choices = sorted(
            [
                (cg_id, cg_attrs.get("alias", cg_id))
                for cg_id, cg_attrs in self._contactgroups.items()
            ],
            key=lambda x: x[1],
        )
        return DualListChoice(choices=cg_choices, rows=20, size=100)

    @override
    def validate_input(self, value: HostContactGroupSpec, varprefix: str, config: Config) -> None:
        if not isinstance(value, dict):
            raise MKUserError(self.name(), "Unknown format.")
        self.load_data()
        self._vs_contactgroups().validate_value(value.get("groups", []), varprefix)

    @override
    def openapi_field(self) -> fields.Nested:
        return fields.Nested(
            HostContactGroup,
            description=self.help(),
        )
