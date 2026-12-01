#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from typing import Any, get_args, Literal, NotRequired, Protocol, TypedDict

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import omd_site
from cmk.ccc.user import UserId
from cmk.gui.default_name import unique_default_name_suggestion
from cmk.gui.exceptions import MKAuthException
from cmk.gui.i18n import _
from cmk.gui.logged_in import LoggedInUser, user
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib import check_mk_automations
from cmk.gui.watolib.configuration_bundle_store import (
    BundleId,
    ConfigBundle,
    ConfigBundleStore,
    is_locked_by_config_bundle,
)
from cmk.gui.watolib.host_attributes import HostAttributes
from cmk.gui.watolib.hosts_and_folders import Folder, FolderTree, Host
from cmk.gui.watolib.password_store import PasswordStore
from cmk.gui.watolib.passwords import load_passwords, remove_password, save_password
from cmk.gui.watolib.pending_changes import PendingChanges
from cmk.gui.watolib.rulesets import (
    AllRulesets,
    FolderRulesets,
    may_edit_ruleset,
    Rule,
    SingleRulesetRecursively,
)
from cmk.ruleset_matcher.definition import RuleGroup, RuleGroupType
from cmk.ruleset_matcher.matcher import RuleSpec
from cmk.utils.agent_registration import HostAgentConnectionMode
from cmk.utils.global_ident_type import GlobalIdent, PROGRAM_ID_DCD, PROGRAM_ID_QUICK_SETUP
from cmk.utils.password_store import PasswordConfig

IdentFinder = Callable[[GlobalIdent | None], str | None]
Entity = Literal["host", "rule", "password", "dcd", "otel_collector"]
Permission = Literal["hosts", "rulesets", "passwords", "dcd_connections", "otel_collector"]
CreateFunction = Callable[[], None]


# TODO: deduplicate with cmk/gui/cee/dcd/_store.py
# NOTE: mypy does not allow DCDConnectionSpec to be Mapping here (see TODO for solution)
# TODO: a cee specific configuration bundle should be implemented as the raw edition does not
#  have dcd connections
DCDConnectionSpec = Any
DCDConnectionDict = dict[str, DCDConnectionSpec]


# TODO: move OTelCollectorBaseSpec to community code to link these types and avoid duplication
class OTelCollectorConfigSpec(TypedDict):
    locked_by: NotRequired[GlobalIdent]


OTelCollectorConfigDict = Mapping[str, OTelCollectorConfigSpec]


@dataclass(frozen=True)
class DomainDefinition:
    entity: Entity
    permission: Permission


ALL_ENTITIES: set[Entity] = set(get_args(Entity))


def bundle_domains() -> Mapping[RuleGroupType, set[DomainDefinition]]:
    domains: set[DomainDefinition] = {
        DomainDefinition(entity="host", permission="hosts"),
        DomainDefinition(entity="rule", permission="rulesets"),
        DomainDefinition(entity="password", permission="passwords"),
    }

    if DCDConnectionHook.domain_definition is not None:
        domains.update({DCDConnectionHook.domain_definition})

    return {RuleGroupType.SPECIAL_AGENTS: domains}


def _get_affected_entities(bundle_group: str | None) -> set[Entity]:
    if bundle_group is None:
        bundle_domain = None
    else:
        group_prefix = bundle_group.split(":", maxsplit=1)[0]
        if group_prefix == "otel_collector":
            entities: set[Entity] = {"otel_collector", "password", "rule"}
            if DCDConnectionHook.domain_definition is not None:
                entities.add("dcd")
            return entities
        try:
            rule_group_type = RuleGroupType(group_prefix)
        except ValueError:
            return ALL_ENTITIES
        bundle_domain = bundle_domains().get(rule_group_type, None)
    return {domain.entity for domain in bundle_domain} if bundle_domain else ALL_ENTITIES


class CreateHost(TypedDict):
    folder: Folder
    name: HostName
    attributes: HostAttributes
    cluster_nodes: NotRequired[Sequence[HostName]]


class CreatePassword(TypedDict):
    id: str
    spec: PasswordConfig


class CreateRule(TypedDict):
    folder: str
    ruleset: str
    spec: RuleSpec[object]


class CreateDCDConnection(TypedDict):
    id: str
    spec: DCDConnectionSpec


@dataclass
class CreateBundleEntities:
    """

    Remarks for Special agents:
        * when creating a special agent rule, the user may select an existing password. In such,
        cases the password shouldn't be part of the bundle, as deletion of the bundle should leave
        the password untouched.
    """

    hosts: Collection[CreateHost] | None = None
    passwords: Collection[CreatePassword] | None = None
    rules: Collection[CreateRule] | None = None
    dcd_connections: Collection[CreateDCDConnection] | None = None


def _dcd_unsupported(*_args: Any, **_kwargs: Any) -> None:
    raise MKGeneralException("DCD not supported")


def _otel_unsupported(*_args: Any, **_kwargs: Any) -> None:
    raise MKGeneralException("OTel collector not supported")


class _CreateDCDConnection(Protocol):
    def __call__(
        self, name: str, dcd: DCDConnectionSpec, *, pending_changes: PendingChanges
    ) -> None: ...


class _EditDCDConnection(Protocol):
    def __call__(
        self, name: str, dcd: DCDConnectionSpec, *, pending_changes: PendingChanges
    ) -> None: ...


class _DeleteDCDConnection(Protocol):
    def __call__(self, name: str, *, pending_changes: PendingChanges) -> None: ...


class DCDConnectionHook:
    load_dcd_connections: Callable[[], DCDConnectionDict] = lambda: {}  # noqa: PIE807
    create_dcd_connection: _CreateDCDConnection = _dcd_unsupported
    edit_dcd_connection: _EditDCDConnection = _dcd_unsupported
    delete_dcd_connection: _DeleteDCDConnection = _dcd_unsupported
    stamp_dcd_locked_by: Callable[[str, GlobalIdent], None] = _dcd_unsupported
    domain_definition: DomainDefinition | None = None


class OTelCollectorHook:
    load_otel_configs: Callable[[], OTelCollectorConfigDict] = lambda: {}  # noqa: PIE807
    delete_otel_config: Callable[[str], None] = _otel_unsupported


@dataclass
class BundleReferences:
    hosts: Sequence[Host] | None = None
    passwords: Sequence[tuple[str, PasswordConfig]] | None = None  # PasswordId, Password
    rules: Sequence[Rule] | None = None
    dcd_connections: Sequence[tuple[str, DCDConnectionSpec]] | None = None
    # OTel configs are created independently via dedicated endpoints and linked to
    # the bundle afterward by stamping locked_by, so they have no CreateBundleEntities counterpart.
    otel_configs: Sequence[tuple[str, OTelCollectorConfigSpec]] | None = None


def special_agent_rules(bundle: BundleReferences) -> Sequence[Rule]:
    """The bundle's special agent rules. A bundle can also own rules of other rule sets that
    complement the special agent."""
    return [
        rule for rule in bundle.rules or () if RuleGroup.is_special_agents_rule(rule.ruleset.name)
    ]


def complementary_rules(bundle: BundleReferences) -> Sequence[Rule]:
    """The bundle's rules that are not special agent rules."""
    return [
        rule
        for rule in bundle.rules or ()
        if not RuleGroup.is_special_agents_rule(rule.ruleset.name)
    ]


def valid_special_agent_bundle(bundle: BundleReferences, *, allow_push_agent: bool = False) -> bool:
    host_conditions = bundle.hosts is not None and len(bundle.hosts) == 1
    agent_rules = special_agent_rules(bundle)
    rule_conditions = len(agent_rules) == 1
    if allow_push_agent and not agent_rules and bundle.hosts and host_conditions:
        attributes = bundle.hosts[0].effective_attributes()
        rule_conditions = (
            attributes.get("cmk_agent_connection") == HostAgentConnectionMode.PUSH.value
            and attributes.get("tag_agent") == "cmk-agent"
        )
    password_conditions = bundle.passwords is None or len(bundle.passwords) == 1
    return host_conditions and rule_conditions and password_conditions


def identify_bundle_references(
    tree: FolderTree,
    bundle_group: str | None,
    bundle_ids: set[BundleId],
    *,
    acting_user: LoggedInUser,
    program_id: str,
    rulespecs_hint: set[str] | None = None,
) -> Mapping[BundleId, BundleReferences]:
    """Identify the configuration references of the configuration bundles.

    NOTE: This may not return all references, as individual entities may not be accessible by the
    current user. (Like passwords)"""
    bundle_id_finder = _prepare_id_finder(program_id, bundle_ids)
    affected_entities = _get_affected_entities(bundle_group)

    bundle_rule_ids = (
        _collect_many(
            _collect_rules(finder=bundle_id_finder, rules=_iter_all_rules(tree, rulespecs_hint))
        )
        if "rule" in affected_entities
        else {}
    )
    bundle_password_ids = (
        _collect_many(
            _collect_passwords(finder=bundle_id_finder, passwords=load_passwords(acting_user))
        )
        if "password" in affected_entities
        else {}
    )
    bundle_hosts = (
        _collect_many(_collect_hosts(finder=bundle_id_finder, hosts=tree.all_hosts().values()))
        if "host" in affected_entities
        else {}
    )
    bundle_dcd_connections = (
        _collect_many(
            _collect_dcd_connections(
                finder=bundle_id_finder,
                dcd_connections=DCDConnectionHook.load_dcd_connections(),
            )
        )
        if "dcd" in affected_entities
        else {}
    )
    bundle_otel_configs = (
        _collect_many(
            _collect_otel_configs(
                finder=bundle_id_finder,
                otel_configs=OTelCollectorHook.load_otel_configs(),
            )
        )
        if "otel_collector" in affected_entities
        else {}
    )
    return {
        bundle_id: BundleReferences(
            hosts=bundle_hosts.get(bundle_id),
            passwords=bundle_password_ids.get(bundle_id),
            rules=bundle_rule_ids.get(bundle_id),
            dcd_connections=bundle_dcd_connections.get(bundle_id),
            otel_configs=bundle_otel_configs.get(bundle_id),
        )
        for bundle_id in bundle_ids
    }


def identify_single_bundle_references(
    tree: FolderTree,
    bundle_id: BundleId,
    bundle_group: str | None = None,
    *,
    acting_user: LoggedInUser,
    program_id: str,
    rulespecs_hint: set[str] | None = None,
) -> BundleReferences:
    """Get references for a single bundle.
    If the bundle group is unknown, the bundle will be loaded first."""
    group = bundle_group or read_config_bundle(bundle_id)["group"]
    references = identify_bundle_references(
        tree,
        group,
        {bundle_id},
        acting_user=acting_user,
        program_id=program_id,
        rulespecs_hint=rulespecs_hint,
    )
    return references[bundle_id]


def read_config_bundle(bundle_id: BundleId) -> ConfigBundle:
    store = ConfigBundleStore()
    all_bundles = store.load_for_reading()
    if bundle_id in all_bundles:
        return all_bundles[bundle_id]

    raise MKGeneralException(f'Configuration bundle "{bundle_id}" does not exist.')


def edit_config_bundle_configuration(
    bundle_id: BundleId, bundle: ConfigBundle, pprint_value: bool
) -> None:
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    if bundle_id not in all_bundles:
        raise MKGeneralException(f'Configuration bundle "{bundle_id}" does not exist.')
    all_bundles[bundle_id] = bundle
    store.save(all_bundles, pprint_value)


class SyncBundle(Protocol):
    """Makes the changes in the bundle. Called after the edited rule is saved."""

    def __call__(
        self, *, pprint_value: bool, debug: bool, pending_changes: PendingChanges
    ) -> None: ...


class _PrepareBundleSync(Protocol):
    """Checks that the user may make the changes in the bundle and returns the SyncBundle that
    makes them. Called before the edited rule is saved."""

    def __call__(self, rule: Rule, *, tree: FolderTree) -> SyncBundle: ...


# Bundle group -> its _PrepareBundleSync. A Quick Setup registers one if an edit of its rule must
# also change other objects of the bundle.
# Example, in the registration of the Quick Setups:
#   bundle_rule_edit_sync[str(quick_setup_azure_v2.id)] = prepare_azure_v2_bundle_sync
bundle_rule_edit_sync: dict[str, _PrepareBundleSync] = {}


def no_bundle_sync(**_kwargs: object) -> None:
    """A SyncBundle that does nothing, for an edit with nothing to sync"""


def prepare_bundle_sync(rule: Rule, *, tree: FolderTree) -> SyncBundle:
    """Call this before an edited rule is saved, and call the result after it is saved.

    The registered preparation raises MKAuthException if the user may not make the changes of the
    sync. As this happens before the save, the edit is not saved either."""
    if not is_locked_by_config_bundle(rule.locked_by, check_reference_exists=False):
        return no_bundle_sync
    bundle_id = BundleId(rule.locked_by["instance_id"])
    if (bundle := ConfigBundleStore().load_for_reading().get(bundle_id)) is None:
        return no_bundle_sync
    if (prepare := bundle_rule_edit_sync.get(bundle["group"])) is None:
        return no_bundle_sync
    return prepare(rule, tree=tree)


def prepare_bundle_objects_sync(
    tree: FolderTree,
    bundle_ident: GlobalIdent,
    *,
    target_rules: Sequence[CreateRule],
    owned_rulesets: Collection[str],
    target_dcd_host_attributes: Mapping[str, object],
    owned_dcd_host_attributes: Collection[str],
) -> SyncBundle:
    """Prepare the sync of the additional rules and the DCD host attributes of a bundle.

    The target rules and the target host attributes are the state that the bundle must have
    after the edit. The sync changes the bundle to this state.

    The sync changes only the rules of the bundle in the owned rule sets, and loads only these rule
    sets. All target rules must be in the owned rule sets. The edited rule is not in them, thus
    the sync does not change it. For each owned rule set, the sync compares the target rule with
    the rule of the bundle:
    * A target rule, but the bundle has no rule: the sync creates the target rule.
    * No target rule, but the bundle has a rule: the sync deletes the rule of the bundle.
    * A target rule, and the bundle has a rule: the sync keeps the rule of the bundle as it is,
      also if its parameters are different from the target rule.

    In the creation rules of the DCD connections of the bundle, the sync changes only the owned
    host attributes. All target host attributes must be owned. The sync sets each owned host
    attribute that is in the target and removes each owned host attribute that is not in the
    target. After the activation, the DCD applies the changed attributes to its hosts.

    Raises ValueError if a target rule or a target host attribute is not owned. Raises
    MKAuthException if the user may not create or delete one of these rules, or may not change
    the DCD connections. The caller calls this function before it saves the edited rule, so then
    nothing is saved."""
    target_rulesets = {rule["ruleset"] for rule in target_rules}
    if not_owned := target_rulesets.difference(owned_rulesets):
        raise ValueError(f"Target rules are not in the owned rule sets: {sorted(not_owned)}")
    if not_owned := set(target_dcd_host_attributes).difference(owned_dcd_host_attributes):
        raise ValueError(f"Target host attributes are not owned: {sorted(not_owned)}")

    finder = _prepare_id_finder(bundle_ident["program_id"], {bundle_ident["instance_id"]})
    current_rules: list[Rule] = []
    # No owned rule sets: there are no rules to sync. With an empty set, _iter_all_rules returns
    # all rules of the site, and the sync would delete all rules of the bundle.
    if owned_rulesets:
        owned_ruleset_rules = _iter_all_rules(tree, set(owned_rulesets))
        current_rules = [rule for _bundle_id, rule in _collect_rules(finder, owned_ruleset_rules)]
    current_rulesets = {rule.ruleset.name for rule in current_rules}
    rules_to_add = [rule for rule in target_rules if rule["ruleset"] not in current_rulesets]
    rules_to_delete = [rule for rule in current_rules if rule.ruleset.name not in target_rulesets]

    # All checks before the edited rule is saved, all changes in sync() after it
    for ruleset_name in sorted(
        {rule["ruleset"] for rule in rules_to_add} | {rule.ruleset.name for rule in rules_to_delete}
    ):
        if not may_edit_ruleset(ruleset_name):
            raise MKAuthException(
                _('You are not permitted to change rules of the rule set "%(ruleset)s".')
                % {"ruleset": ruleset_name}
            )

    # In each creation rule of the bundle's DCD connections, set the owned host attributes to the
    # target. Edit a connection only if this changes it.
    dcd_connections_to_edit = []
    for _bundle_id, (connection_id, spec) in _collect_dcd_connections(
        finder, DCDConnectionHook.load_dcd_connections()
    ):
        new_spec = deepcopy(spec)
        _connector_type, connector_spec = new_spec["connector"]
        for creation_rule in connector_spec["creation_rules"]:
            attributes = dict(creation_rule["host_attributes"])
            for name in owned_dcd_host_attributes:
                if name in target_dcd_host_attributes:
                    attributes[name] = target_dcd_host_attributes[name]
                else:
                    attributes.pop(name, None)
            creation_rule["host_attributes"] = list(attributes.items())
        if new_spec != spec:
            dcd_connections_to_edit.append((connection_id, new_spec))

    # As the REST API of the DCD connections. "wato.edit" is checked by the rule edit.
    if dcd_connections_to_edit and not user.may("wato.dcd_connections"):
        raise MKAuthException(
            _("You are not permitted to change the connections of the dynamic host management.")
        )

    def sync(*, pprint_value: bool, debug: bool, pending_changes: PendingChanges) -> None:
        if rules_to_add:
            _prepare_create_rules(
                tree,
                bundle_ident,
                rules_to_add,
                pprint_value=pprint_value,
                debug=debug,
                pending_changes=pending_changes,
            )()
        if rules_to_delete:
            _delete_rules(
                rules_to_delete,
                pprint_value=pprint_value,
                debug=debug,
                pending_changes=pending_changes,
            )
        for connection_id, new_spec in dcd_connections_to_edit:
            DCDConnectionHook.edit_dcd_connection(
                connection_id, new_spec, pending_changes=pending_changes
            )

    return sync


def _validate_and_prepare_create_calls(
    tree: FolderTree,
    bundle_ident: GlobalIdent,
    entities: CreateBundleEntities,
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> list[CreateFunction]:
    create_functions = []
    if entities.passwords:
        create_functions.append(
            _prepare_create_passwords(
                bundle_ident,
                entities.passwords,
                # Including the passwords the user may not use, see password_id_in_use()
                PasswordStore().load_for_reading(),
                acting_user=acting_user,
                pprint_value=pprint_value,
                pending_changes=pending_changes,
            )
        )
    if entities.hosts:
        create_functions.append(
            _prepare_create_hosts(
                bundle_ident,
                entities.hosts,
                acting_user=acting_user,
                pprint_value=pprint_value,
                pending_changes=pending_changes,
            )
        )
    if entities.rules:
        create_functions.append(
            _prepare_create_rules(
                tree,
                bundle_ident,
                entities.rules,
                pprint_value=pprint_value,
                debug=debug,
                pending_changes=pending_changes,
            )
        )
    if entities.dcd_connections:
        create_functions.append(
            _prepare_create_dcd_connections(
                bundle_ident,
                entities.dcd_connections,
                DCDConnectionHook.load_dcd_connections(),
                pending_changes=pending_changes,
            )
        )
    return create_functions


def create_config_bundle(
    tree: FolderTree,
    bundle_id: BundleId,
    bundle: ConfigBundle,
    entities: CreateBundleEntities,
    *,
    acting_user: LoggedInUser,
    user_permissions: UserPermissions,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> None:
    bundle_ident = GlobalIdent(
        site_id=omd_site(), program_id=bundle["program_id"], instance_id=bundle_id
    )
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    if bundle_id in all_bundles:
        raise MKGeneralException(f'Configuration bundle "{bundle_id}" already exists.')

    try:
        create_functions = _validate_and_prepare_create_calls(
            tree,
            bundle_ident,
            entities,
            acting_user=acting_user,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
    except Exception as e:
        raise MKGeneralException(
            f'Configuration bundle "{bundle_id}" failed validation: {e}'
        ) from e

    all_bundles[bundle_id] = bundle
    store.save(all_bundles, pprint_value)
    try:
        for create_function in create_functions:
            create_function()
    except Exception as e:
        delete_config_bundle(
            tree,
            bundle_id,
            acting_user=acting_user,
            user_permissions=user_permissions,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
        raise MKGeneralException(f'Failed to create configuration bundle "{bundle_id}"') from e


def create_quick_setup_bundle(
    title: str,
    comment: str,
    owned_by: UserId | None,
    bundle_group: str,
    name_template: str,
    *,
    pprint_value: bool,
) -> tuple[BundleId, GlobalIdent]:
    """Create and persist a new QuickSetup configuration bundle.

    Returns the generated bundle ID and its GlobalIdent for stamping locked_by on linked configs.
    """
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    bundle_id = BundleId(
        unique_default_name_suggestion(name_template, used_names=all_bundles.keys())
    )
    bundle_ident = GlobalIdent(
        site_id=omd_site(),
        program_id=PROGRAM_ID_QUICK_SETUP,
        instance_id=bundle_id,
    )
    all_bundles[bundle_id] = ConfigBundle(
        title=title,
        comment=comment,
        owned_by=owned_by,
        group=bundle_group,
        program_id=PROGRAM_ID_QUICK_SETUP,
    )
    store.save(all_bundles, pprint_value)
    return bundle_id, bundle_ident


def delete_config_bundle(
    tree: FolderTree,
    bundle_id: BundleId,
    *,
    acting_user: LoggedInUser,
    user_permissions: UserPermissions,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
    rulespecs_hint: set[str] | None = None,
) -> None:
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    if (bundle := all_bundles.pop(bundle_id, None)) is None:
        raise MKGeneralException(f'Configuration bundle "{bundle_id}" does not exist.')

    references = identify_bundle_references(
        tree,
        bundle["group"],
        {bundle_id},
        acting_user=acting_user,
        program_id=bundle["program_id"],
        rulespecs_hint=rulespecs_hint,
    )[bundle_id]
    # First check permissions for all the needed deletions
    _user_may_delete_config_bundle_objects(
        tree, bundle_id, references, acting_user, user_permissions
    )

    # we have to delete the bundle itself first, so the overview page doesn't error out
    # when someone refreshes it while the deletion is in progress
    store.save(all_bundles, pprint_value)
    delete_config_bundle_objects(
        tree,
        references,
        acting_user=acting_user,
        pprint_value=pprint_value,
        debug=debug,
        pending_changes=pending_changes,
    )


def _user_may_delete_config_bundle_objects(
    tree: FolderTree,
    bundle_id: BundleId,
    references: BundleReferences,
    acting_user: LoggedInUser,
    user_permissions: UserPermissions,
) -> None:
    bundle = read_config_bundle(bundle_id)
    owned_by = bundle.get("owned_by")

    # Only admins may delete bundles which were created by an admin
    if (
        owned_by
        and "admin" in user_permissions.roles_of_user(UserId(owned_by))
        and "admin" not in acting_user.role_ids
    ):
        raise MKAuthException(
            _(
                "You are not permitted to perform this action. Only an admin is permitted to "
                "delete a bundle which was created by an admin."
            )
        )

    # Adhere to the structure used in delete_config_bundle_objects()
    if references.rules:
        pass
    if references.hosts:
        _user_may_delete_hosts(references.hosts, acting_user)
    if references.passwords:
        _user_may_delete_passwords(owned_by, acting_user)
    if references.dcd_connections:
        _user_may_delete_hosts(
            (
                host
                for _dcd_id, host in _collect_hosts(
                    _prepare_id_finder(
                        PROGRAM_ID_DCD,
                        {dcd_id for dcd_id, _spec in references.dcd_connections},
                    ),
                    tree.all_hosts().values(),
                )
            ),
            acting_user,
        )


def delete_config_bundle_objects(
    tree: FolderTree,
    references: BundleReferences,
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> None:
    # delete resources in inverse order to create, as rules may reference hosts for example
    if references.rules:
        _delete_rules(
            references.rules,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
    if references.hosts:
        _delete_hosts(
            references.hosts,
            acting_user=acting_user,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
    if references.passwords:
        _delete_passwords(
            references.passwords,
            acting_user=acting_user,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
        )
    if references.dcd_connections:
        _delete_dcd_connections(
            tree,
            references.dcd_connections,
            acting_user=acting_user,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
        )
    if references.otel_configs:
        _delete_otel_configs(references.otel_configs)


def _collect_many[T](values: Iterable[tuple[str, T]]) -> Mapping[BundleId, Sequence[T]]:
    mapping: dict[BundleId, list[T]] = {}
    for bundle_id_str, value in values:
        bundle_id = BundleId(bundle_id_str)
        if bundle_id in mapping:
            mapping[bundle_id].append(value)
        else:
            mapping[bundle_id] = [value]

    return mapping


def _collect_hosts(finder: IdentFinder, hosts: Iterable[Host]) -> Iterable[tuple[str, Host]]:
    for host in hosts:
        if bundle_id := finder(host.locked_by()):
            yield bundle_id, host


def _get_host_attributes(bundle_ident: GlobalIdent, params: CreateHost) -> HostAttributes:
    attributes = params["attributes"]
    attributes["locked_by"] = [
        bundle_ident["site_id"],
        bundle_ident["program_id"],
        bundle_ident["instance_id"],
    ]
    return attributes


def _prepare_create_hosts(
    bundle_ident: GlobalIdent,
    hosts: Iterable[CreateHost],
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> CreateFunction:
    folder_getter = itemgetter("folder")
    hosts_sorted_by_folder: list[CreateHost] = sorted(hosts, key=folder_getter)
    folder_and_valid_hosts = []

    folder: Folder
    for folder, hosts_iter in groupby(hosts_sorted_by_folder, key=folder_getter):
        folder.prepare_create_hosts(acting_user=acting_user)
        valid_hosts = [
            (
                host["name"],
                folder.verify_and_update_host_details(
                    host["name"],
                    _get_host_attributes(bundle_ident, host),
                    acting_user=acting_user,
                ),
                host.get("cluster_nodes"),
            )
            for host in hosts_iter
        ]

        folder_and_valid_hosts.append((folder, valid_hosts))

    def create() -> None:
        for f, validated_hosts in folder_and_valid_hosts:
            f.create_validated_hosts(
                validated_hosts,
                pprint_value=pprint_value,
                pending_changes=pending_changes,
                acting_user=acting_user,
            )

    return create


def _user_may_delete_hosts(hosts: Iterable[Host], acting_user: LoggedInUser) -> None:
    folder_getter = itemgetter(0)
    folders_and_hosts = sorted(
        ((host.folder(), host) for host in hosts),
        key=folder_getter,
    )
    for folder, host_iter in groupby(folders_and_hosts, key=folder_getter):  # type: Folder, Iterable[tuple[Folder, Host]]
        host_names = [host.name() for _folder, host in host_iter]
        folder.user_may_delete_hosts(
            host_names,
            allow_locked_deletion=True,
            acting_user=acting_user,
        )


def _delete_hosts(
    hosts: Iterable[Host],
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> None:
    folder_getter = itemgetter(0)
    folders_and_hosts = sorted(
        ((host.folder(), host) for host in hosts),
        key=folder_getter,
    )
    for folder, host_iter in groupby(folders_and_hosts, key=folder_getter):  # type: Folder, Iterable[tuple[Folder, Host]]
        host_names = [host.name() for _folder, host in host_iter]
        folder.delete_hosts(
            host_names,
            automation=check_mk_automations.delete_hosts,
            allow_locked_deletion=True,
            pprint_value=pprint_value,
            debug=debug,
            pending_changes=pending_changes,
            acting_user=acting_user,
        )


def _collect_passwords(
    finder: IdentFinder, passwords: Mapping[str, PasswordConfig]
) -> Iterable[tuple[str, tuple[str, PasswordConfig]]]:
    for password_id, password in passwords.items():
        if bundle_id := finder(password.get("locked_by")):
            yield bundle_id, (password_id, password)


def _prepare_create_passwords(
    bundle_ident: GlobalIdent,
    create_passwords: Collection[CreatePassword],
    all_passwords: Mapping[str, PasswordConfig],
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> CreateFunction:
    for password in create_passwords:
        if password["id"] in all_passwords:
            raise MKGeneralException(f'Password with id "{password["id"]}" already exists.')

    def create() -> None:
        for pw in create_passwords:
            spec = pw["spec"]
            spec["locked_by"] = bundle_ident
            spec["owned_by"] = acting_user.id
            save_password(
                pw["id"],
                spec,
                new_password=True,
                pprint_value=pprint_value,
                pending_changes=pending_changes,
            )

    return create


def _user_may_delete_passwords(
    owned_by: str | None,
    acting_user: LoggedInUser,
) -> None:
    # If the current user is different from the one who created the bundle, they need
    # permission to edit all passwords in order to (find and) delete the password.
    if not acting_user.may("wato.edit_all_passwords") and owned_by and owned_by != acting_user.id:
        raise MKAuthException(_("You are not permitted to perform this action."))


def _delete_passwords(
    passwords: Iterable[tuple[str, PasswordConfig]],
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    pending_changes: PendingChanges,
) -> None:
    for password_id, _password in passwords:
        remove_password(
            password_id,
            acting_user=acting_user,
            pprint_value=pprint_value,
            pending_changes=pending_changes,
        )


def _iter_all_rules(
    tree: FolderTree, rulespecs: set[str] | None
) -> Iterable[tuple[Folder, int, Rule]]:
    if rulespecs:
        for rulespec in rulespecs:
            ruleset = SingleRulesetRecursively.load_single_ruleset_recursively(tree, rulespec).get(
                rulespec
            )
            yield from ruleset.get_rules()

    else:
        all_rulesets = AllRulesets.load_all_rulesets(tree)
        for ruleset in all_rulesets.get_rulesets().values():
            yield from ruleset.get_rules()


def _collect_rules(
    finder: IdentFinder, rules: Iterable[tuple[Folder, int, Rule]]
) -> Iterable[tuple[str, Rule]]:
    for _folder, _idx, rule in rules:
        if bundle_id := finder(rule.locked_by):
            yield bundle_id, rule


def _prepare_create_rules(
    tree: FolderTree,
    bundle_ident: GlobalIdent,
    rules: Iterable[CreateRule],
    *,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> CreateFunction:
    validated_data = []
    # sort by folder, then ruleset
    sorted_rules = sorted(rules, key=itemgetter("folder", "ruleset"))
    for folder_name, rule_iter_outer in groupby(sorted_rules, key=itemgetter("folder")):  # type: str, Iterable[CreateRule]
        folder = tree.folder(folder_name)
        folder_rulesets = FolderRulesets.load_folder_rulesets(folder)
        folder_rules = []

        for ruleset_name, rule_iter_inner in groupby(rule_iter_outer, key=itemgetter("ruleset")):  # type: str, Iterable[CreateRule]
            ruleset = folder_rulesets.get(ruleset_name)
            existing_ids = {rule.id for _, _, rule in ruleset.get_rules()}
            for create_rule in rule_iter_inner:
                if create_rule["spec"]["id"] in existing_ids:
                    raise MKGeneralException(
                        f'Rule with id "{create_rule["spec"]["id"]}" already exists.'
                    )

                rule = Rule.from_config(folder, ruleset, create_rule["spec"])
                rule.locked_by = bundle_ident
                folder_rules.append(rule)

        validated_data.append((folder, folder_rulesets, folder_rules))

    def create() -> None:
        for f, rulesets, new_rules in validated_data:
            for rule in new_rules:
                index = rule.ruleset.append_rule(f, rule)
                rule.ruleset.add_new_rule_change(index, f, rule, pending_changes=pending_changes)

            rulesets.save_folder(pprint_value=pprint_value, debug=debug)

    return create


def _delete_rules(
    rules: Iterable[Rule],
    *,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> None:
    folder_getter = itemgetter(0)
    sorted_rules = sorted(((rule.folder, rule) for rule in rules), key=folder_getter)
    for folder, rule_iter in groupby(sorted_rules, key=folder_getter):  # type: Folder, Iterable[tuple[Folder, Rule]]
        rulesets = FolderRulesets.load_folder_rulesets(folder)
        for _folder, rule in rule_iter:
            # the rule objects loaded into `rulesets` are different instances
            ruleset = rulesets.get(rule.ruleset.name)
            actual_rule = ruleset.get_rule_by_id(rule.id)
            rulesets.get(rule.ruleset.name).delete_rule(
                actual_rule, create_change=True, pending_changes=pending_changes
            )

        rulesets.save_folder(pprint_value=pprint_value, debug=debug)


def _collect_dcd_connections(
    finder: IdentFinder, dcd_connections: DCDConnectionDict
) -> Iterable[tuple[str, tuple[str, DCDConnectionSpec]]]:
    for connection_id, connection in dcd_connections.items():
        if bundle_id := finder(connection.get("locked_by")):
            yield bundle_id, (connection_id, connection)


def _prepare_create_dcd_connections(
    bundle_ident: GlobalIdent,
    new_connections: Collection[CreateDCDConnection],
    current_connections: DCDConnectionDict,
    *,
    pending_changes: PendingChanges,
) -> CreateFunction:
    for connection in new_connections:
        if connection["id"] in current_connections:
            raise MKGeneralException(f'DCD Connection with id "{connection["id"]}" already exists.')

    def create() -> None:
        for dcd_connection in new_connections:
            spec = dcd_connection["spec"]
            DCDConnectionHook.create_dcd_connection(
                dcd_connection["id"],
                {**spec, "locked_by": bundle_ident},
                pending_changes=pending_changes,
            )

    return create


def _delete_dcd_connections(
    tree: FolderTree,
    dcd_connections: Sequence[tuple[str, DCDConnectionSpec]],
    *,
    acting_user: LoggedInUser,
    pprint_value: bool,
    debug: bool,
    pending_changes: PendingChanges,
) -> None:
    for dcd_connection_id, _spec in dcd_connections:
        DCDConnectionHook.delete_dcd_connection(dcd_connection_id, pending_changes=pending_changes)

    _delete_hosts(
        (
            host
            for _dcd_id, host in _collect_hosts(
                _prepare_id_finder(PROGRAM_ID_DCD, {dcd_id for dcd_id, _spec in dcd_connections}),
                tree.all_hosts().values(),
            )
        ),
        acting_user=acting_user,
        pprint_value=pprint_value,
        debug=debug,
        pending_changes=pending_changes,
    )


def _collect_otel_configs(
    finder: IdentFinder, otel_configs: OTelCollectorConfigDict
) -> Iterable[tuple[str, tuple[str, OTelCollectorConfigSpec]]]:
    for config_id, config in otel_configs.items():
        if bundle_id := finder(config.get("locked_by")):
            yield bundle_id, (config_id, config)


def _delete_otel_configs(
    otel_configs: Sequence[tuple[str, OTelCollectorConfigSpec]],
) -> None:
    for config_id, _spec in otel_configs:
        OTelCollectorHook.delete_otel_config(config_id)


def _prepare_id_finder(program_id: str, instance_ids: Container[str]) -> IdentFinder:
    def find_matching_id(
        ident: GlobalIdent | None,
    ) -> str | None:
        if (
            ident is not None
            and ident["program_id"] == program_id
            and ident["instance_id"] in instance_ids
        ):
            return ident["instance_id"]
        return None

    return find_matching_id
