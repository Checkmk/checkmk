#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from uuid import uuid4

from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import omd_site, SiteId
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKAuthException
from cmk.gui.http import request
from cmk.gui.i18n import _
from cmk.gui.logged_in import user
from cmk.gui.permissions import all_permissions
from cmk.gui.quick_setup.v0_unstable.definitions import (
    QSHostName,
    QSHostPath,
    QSSiteSelection,
    UniqueBundleIDStr,
)
from cmk.gui.quick_setup.v0_unstable.predefined._common import (
    collect_params_with_defaults_from_form_data,
    collect_passwords_from_form_data,
    find_id_in_form_data,
)
from cmk.gui.quick_setup.v0_unstable.predefined._utils import (
    existing_folder_from_path,
    normalize_folder_path_str,
)
from cmk.gui.quick_setup.v0_unstable.setups import ProgressLogger, StepStatus
from cmk.gui.quick_setup.v0_unstable.type_defs import ParsedFormData
from cmk.gui.site_config import is_replication_enabled, site_is_local
from cmk.gui.user_sites import activation_sites
from cmk.gui.utils.roles import UserPermissions, UserPermissionSerializableConfig
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.automations import (
    fetch_service_discovery_background_job_status,
    make_automation_config,
    remote_automation_config_from_site_config,
)
from cmk.gui.watolib.config_domain_name import CORE
from cmk.gui.watolib.configuration_bundle_store import BundleId, ConfigBundle
from cmk.gui.watolib.configuration_bundles import (
    create_config_bundle,
    CreateBundleEntities,
    CreateDCDConnection,
    CreateHost,
    CreatePassword,
    CreateRule,
    delete_config_bundle,
    no_bundle_sync,
    prepare_bundle_objects_sync,
    SyncBundle,
)
from cmk.gui.watolib.host_attributes import all_host_attributes, HostAttributes
from cmk.gui.watolib.hosts_and_folders import (
    _normalize_folder_name,
    Folder,
    FolderTree,
    Host,
)
from cmk.gui.watolib.passwords import load_passwords
from cmk.gui.watolib.pending_changes import (
    Change,
    ChangeScope,
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.gui.watolib.rulesets import may_edit_ruleset, Rule
from cmk.gui.watolib.services import (
    DiscoveryAction,
    DiscoveryResult,
    get_check_table,
    perform_fix_all,
    ServiceDiscoveryBackgroundJob,
)
from cmk.gui.watolib.sidebar_reload import sidebar_reload_change_hook
from cmk.gui.watolib.sites import ReplicationStatusFetcher
from cmk.livestatus_client import SiteConfiguration
from cmk.password_store.v1 import Secret
from cmk.ruleset_matcher.definition import RuleGroup
from cmk.ruleset_matcher.matcher import RuleConditionsSpec, RuleOptionsSpec, RuleSpec
from cmk.rulesets.v1.form_specs import Dictionary
from cmk.utils.automation_config import LocalAutomationConfig, RemoteAutomationConfig
from cmk.utils.global_ident_type import GlobalIdent, PROGRAM_ID_QUICK_SETUP
from cmk.utils.password_store import PasswordConfig as StorePassword
from cmk.web.utils.urls import makeuri_contextless


class DCDHook:
    create_dcd_connections: Callable[
        [BundleId, SiteId, HostName, Folder], list[CreateDCDConnection]
    ] = lambda *_args: []


def _sanitize_folder_path(
    tree: FolderTree, folder_path: str, *, pprint_value: bool, pending_changes: PendingChanges
) -> Folder:
    """Attempt to get the folder from the folder path. If the folder does not exist, create it.
    Returns the folder object."""
    sanitized_folder_path = normalize_folder_path_str(folder_path)
    if folder := existing_folder_from_path(tree, sanitized_folder_path):
        return folder

    folder = tree.root_folder()
    for title in sanitized_folder_path.split("/"):
        name = _normalize_folder_name(title)
        folder = (
            folder.subfolder_by_title(title)
            or folder.subfolder(name)
            or folder.create_subfolder(
                name=name,
                title=title,
                attributes={},
                pprint_value=pprint_value,
                pending_changes=pending_changes,
                acting_user=user,
            )
        )
    return folder


def create_special_agent_host_from_form_data(
    host_name: HostName,
    site_id: SiteId,
    folder: Folder,
) -> CreateHost:
    return CreateHost(
        name=host_name,
        folder=folder,
        attributes=HostAttributes(
            tag_address_family="no-ip",
            tag_agent="special-agents",
            tag_piggyback="auto-piggyback",
            tag_snmp_ds="no-snmp",
            site=site_id,
        ),
    )


def create_passwords(
    passwords: Mapping[str, Secret[str]],
    bundle_id: BundleId,
) -> Sequence[CreatePassword]:
    """Create the password entities.

    The owner is set to Administrators! So this should only be used for users that are allowed to
    edit all passwords.
    """
    return [
        CreatePassword(
            id=pw_id,
            spec=StorePassword(
                title=f"{bundle_id}_password",
                comment="",
                docu_url="",
                password=password.reveal(),
                owned_by=None,
                shared_with=[],
            ),
        )
        for pw_id, password in passwords.items()
    ]


def create_rule(
    params: Mapping[str, object],
    host_name: str,
    host_path: str,
    rulespec_name: str,
    bundle_id: BundleId,
    site_id: str,
) -> CreateRule:
    return create_bundle_rule(
        params=params,
        host_path=host_path,
        rulespec_name=rulespec_name,
        condition=RuleConditionsSpec(
            host_tags={},
            host_label_groups=[],
            host_name=[host_name],
            host_folder=host_path,
        ),
        bundle_id=bundle_id,
        site_id=site_id,
    )


def create_bundle_rule(
    params: Mapping[str, object],
    host_path: str,
    rulespec_name: str,
    condition: RuleConditionsSpec,
    bundle_id: BundleId,
    site_id: str,
    description: str = "",
) -> CreateRule:
    """A rule that is locked by the Quick Setup bundle, so that it is deleted with it."""
    return CreateRule(
        folder=host_path,
        ruleset=rulespec_name,
        spec=RuleSpec(
            value=params,
            id=str(uuid4()),
            locked_by=GlobalIdent(
                site_id=site_id,
                program_id=PROGRAM_ID_QUICK_SETUP,
                instance_id=bundle_id,
            ),
            condition=condition,
            options=RuleOptionsSpec(disabled=False, description=description),
        ),
    )


def create_and_save_special_agent_bundle(
    special_agent_name: str,
    parameter_form: Dictionary,
    all_stages_form_data: ParsedFormData,
    progress_logger: ProgressLogger,
    tree: FolderTree,
) -> str:
    return _create_and_save_special_agent_bundle(
        special_agent_name=special_agent_name,
        parameter_form=parameter_form,
        all_stages_form_data=all_stages_form_data,
        collect_params=collect_params_with_defaults_from_form_data,
        progress_logger=progress_logger,
        tree=tree,
    )


# Rules of other rule sets that complement the special agent rule. Arguments: the special agent
# rule's value, bundle id, site id and the folder of the special agent host.
type AdditionalRules = Callable[
    [Mapping[str, object], BundleId, SiteId, Folder], Sequence[CreateRule]
]


def _no_additional_rules(*_args: object) -> Sequence[CreateRule]:
    return ()


# Host attributes that the dynamic host management sets on the hosts it creates, in addition to
# its default ones or instead of them. Argument: the special agent rule's value.
type AdditionalDCDHostAttributes = Callable[[Mapping[str, object]], Sequence[tuple[str, object]]]


def _no_additional_dcd_host_attributes(
    _params: Mapping[str, object],
) -> Sequence[tuple[str, object]]:
    return ()


def _ensure_known_host_attributes(host_attributes: Sequence[tuple[str, object]]) -> None:
    # An unknown attribute makes the dynamic host management fail later, when it creates a host.
    known = all_host_attributes(
        active_config.wato_host_attrs, active_config.tags.get_tag_groups_by_topic()
    )
    if unknown := sorted(name for name, _value in host_attributes if name not in known):
        raise ValueError(f"Unknown host attributes: {', '.join(unknown)}")


def _with_host_attributes(
    connections: Sequence[CreateDCDConnection], host_attributes: Sequence[tuple[str, object]]
) -> list[CreateDCDConnection]:
    result = deepcopy(list(connections))
    for connection in result:
        _connector_type, connector_spec = connection["spec"]["connector"]
        for creation_rule in connector_spec["creation_rules"]:
            # An attribute the connection already sets gets the value of the Quick Setup.
            attributes = {**dict(creation_rule["host_attributes"]), **dict(host_attributes)}
            creation_rule["host_attributes"] = list(attributes.items())
    return result


def prepare_special_agent_bundle_sync(
    rule: Rule,
    *,
    additional_rules: AdditionalRules,
    owned_rulesets: Collection[str],
    additional_dcd_host_attributes: AdditionalDCDHostAttributes,
    owned_dcd_host_attributes: Collection[str],
    tree: FolderTree,
) -> SyncBundle:
    """Prepare the sync after an edit of the special agent rule of a Quick Setup bundle.

    On save, the Quick Setup makes additional rules and DCD host attributes from the value of the
    special agent rule. The sync creates, deletes or changes them so that they agree with the new
    value of the rule. For an edit of a different rule, there is nothing to sync."""
    if not RuleGroup.is_special_agents_rule(rule.ruleset.name) or rule.locked_by is None:
        return no_bundle_sync
    dcd_host_attributes = additional_dcd_host_attributes(rule.value)
    _ensure_known_host_attributes(dcd_host_attributes)
    return prepare_bundle_objects_sync(
        tree,
        rule.locked_by,
        target_rules=additional_rules(
            rule.value,
            BundleId(rule.locked_by["instance_id"]),
            SiteId(rule.locked_by["site_id"]),
            rule.folder,
        ),
        owned_rulesets=owned_rulesets,
        target_dcd_host_attributes=dict(dcd_host_attributes),
        owned_dcd_host_attributes=owned_dcd_host_attributes,
    )


def create_and_save_special_agent_bundle_custom_collect_params(
    special_agent_name: str,
    parameter_form: Dictionary,
    all_stages_form_data: ParsedFormData,
    custom_collect_params: Callable[[ParsedFormData, Dictionary], Mapping[str, object]],
    progress_logger: ProgressLogger,
    tree: FolderTree,
    additional_rules: AdditionalRules = _no_additional_rules,
    additional_dcd_host_attributes: AdditionalDCDHostAttributes = (
        _no_additional_dcd_host_attributes
    ),
) -> str:
    return _create_and_save_special_agent_bundle(
        special_agent_name=special_agent_name,
        parameter_form=parameter_form,
        all_stages_form_data=all_stages_form_data,
        collect_params=custom_collect_params,
        progress_logger=progress_logger,
        tree=tree,
        additional_rules=additional_rules,
        additional_dcd_host_attributes=additional_dcd_host_attributes,
    )


def _find_bundle_id(all_stages_form_data: ParsedFormData) -> BundleId:
    bundle_id = find_id_in_form_data(form_data=all_stages_form_data, target_key=UniqueBundleIDStr)
    if bundle_id is None:
        raise ValueError("No bundle id found")
    return BundleId(bundle_id)


def convert_explicit_passwords_to_stored_passwords(
    rule_params: Mapping, explicit_password_ids: set[str]
) -> Mapping[str, object]:
    """Passwords that are explicitly set in the form data are replaced with a reference to the
    password to be created in the password store

    Notes:
        * assumed that the password store entry will get the same id as the password id
        * passwords can be nested in dictionaries, lists and cascading choices
    """
    return {
        key: _convert_explicit_password_to_stored_password(value, explicit_password_ids)
        for key, value in rule_params.items()
    }


def _convert_explicit_password_to_stored_password(
    value: object, explicit_password_ids: set[str]
) -> object:
    match value:
        case ("cmk_postprocessed", "explicit_password", (pw_id, _password)) if (
            pw_id in explicit_password_ids
        ):
            return ("cmk_postprocessed", "stored_password", (pw_id, ""))
        case dict():
            return convert_explicit_passwords_to_stored_passwords(value, explicit_password_ids)
        case list():
            return [
                _convert_explicit_password_to_stored_password(element, explicit_password_ids)
                for element in value
            ]
        case tuple():
            return tuple(
                _convert_explicit_password_to_stored_password(element, explicit_password_ids)
                for element in value
            )
        case _:
            return value


def _extract_explicit_password_entities(
    bundle_id: BundleId,
    parameter_form: Dictionary,
    all_stages_form_data: ParsedFormData,
    params: Mapping[str, object],
) -> tuple[Mapping[str, object], Sequence[CreatePassword]]:
    """Extracts the explicit passwords from the form data and creates password entities for them."""
    collected_passwords = collect_passwords_from_form_data(all_stages_form_data, parameter_form)

    stored_passwords = load_passwords(user)
    # We need to filter out the passwords that are already stored in the password store since
    # they should be independent of the configuration bundle
    explicit_passwords = {
        pwid: pw for pwid, pw in collected_passwords.items() if pwid not in stored_passwords
    }
    params = convert_explicit_passwords_to_stored_passwords(params, set(explicit_passwords.keys()))

    password_entities = create_passwords(
        passwords=explicit_passwords,
        bundle_id=bundle_id,
    )
    return params, password_entities


def _ensure_user_may_create_rules(rules: Sequence[CreateRule]) -> None:
    # The Quick Setup pages need "wato.rulesets", but some rule sets need more permissions.
    for rule in rules:
        if not may_edit_ruleset(rule["ruleset"]):
            raise MKAuthException(
                _('You are not permitted to create rules of the rule set "%(ruleset)s".')
                % {"ruleset": rule["ruleset"]}
            )


def _create_and_save_special_agent_bundle(
    special_agent_name: str,
    parameter_form: Dictionary,
    all_stages_form_data: ParsedFormData,
    collect_params: Callable[[ParsedFormData, Dictionary], Mapping[str, object]],
    progress_logger: ProgressLogger,
    tree: FolderTree,
    additional_rules: AdditionalRules = _no_additional_rules,
    additional_dcd_host_attributes: AdditionalDCDHostAttributes = (
        _no_additional_dcd_host_attributes
    ),
) -> str:
    rulespec_name = RuleGroup.SpecialAgents(special_agent_name)
    bundle_id = _find_bundle_id(all_stages_form_data)

    host_name = find_id_in_form_data(all_stages_form_data, QSHostName)
    host_path = find_id_in_form_data(all_stages_form_data, QSHostPath)

    if host_name is None or host_path is None:
        raise ValueError("Host name or host path not found in form data")

    site_selection = find_id_in_form_data(all_stages_form_data, QSSiteSelection)
    site_id = SiteId(site_selection) if site_selection else omd_site()
    params = collect_params(all_stages_form_data, parameter_form)

    password_entities: Sequence[CreatePassword] | None
    if user.may("wato.edit_all_passwords"):
        # We only extract the passwords if the user can edit all passwords. This is mainly because
        # we would otherwise need to specify a contact group for the passwords.
        params, password_entities = _extract_explicit_password_entities(
            bundle_id, parameter_form, all_stages_form_data, params
        )
    else:
        password_entities = None

    pending_changes = PendingChanges(
        activation_sites=activation_sites(active_config.sites),
        local_site=omd_site(),
        acting_user=user.id,
        store=PendingChangesStore(),
        hooks=(
            make_audit_log_change_hook(use_git=active_config.wato_use_git),
            sidebar_reload_change_hook,
            index_update_change_hook,
        ),
    )
    # TODO: The sanitize function is likely to change once we have a folder FormSpec.
    folder = _sanitize_folder_path(
        tree,
        host_path,
        pprint_value=active_config.wato_pprint_config,
        pending_changes=pending_changes,
    )
    validated_host_name = HostName(host_name)
    rules = [
        create_rule(
            params=params,
            host_name=validated_host_name,
            host_path=folder.path(),
            rulespec_name=rulespec_name,
            bundle_id=bundle_id,
            site_id=site_id,
        ),
        *additional_rules(params, bundle_id, site_id, folder),
    ]
    _ensure_user_may_create_rules(rules)
    dcd_host_attributes = additional_dcd_host_attributes(params)
    _ensure_known_host_attributes(dcd_host_attributes)
    progress_logger.log_new_progress_step(
        "create_config_bundle", "Create underlying configurations"
    )
    user_permissions = UserPermissions.from_config(active_config, all_permissions())
    create_config_bundle(
        tree,
        acting_user=user,
        bundle_id=bundle_id,
        bundle=ConfigBundle(
            title=f"{bundle_id}_config",
            comment="",
            owned_by=user.id,
            group=rulespec_name,
            program_id=PROGRAM_ID_QUICK_SETUP,
        ),
        entities=CreateBundleEntities(
            hosts=[
                create_special_agent_host_from_form_data(
                    host_name=validated_host_name, folder=folder, site_id=site_id
                )
            ],
            passwords=password_entities,
            rules=rules,
            dcd_connections=_with_host_attributes(
                DCDHook.create_dcd_connections(bundle_id, site_id, validated_host_name, folder),
                dcd_host_attributes,
            ),
        ),
        user_permissions=user_permissions,
        pprint_value=active_config.wato_pprint_config,
        debug=active_config.debug,
        pending_changes=pending_changes,
    )
    progress_logger.update_progress_step_status("create_config_bundle", StepStatus.COMPLETED)
    if not _service_discovery_possible(
        site_id, site_config=active_config.sites[site_id], debug=active_config.debug
    ):
        progress_logger.log_new_progress_step(
            "service_discovery",
            "Skipping service discovery as target site is unreachable",
            status=StepStatus.COMPLETED,
        )
    else:
        progress_logger.log_new_progress_step("service_discovery", "Run service discovery")
        try:
            _run_service_discovery(
                tree,
                host_name,
                site_id,
                automation_config=make_automation_config(active_config.sites[site_id]),
                user_permission_config=user_permissions.to_serializable_config(),
                pprint_value=active_config.wato_pprint_config,
                debug=active_config.debug,
                use_git=active_config.wato_use_git,
                pending_changes=pending_changes,
            )
        except Exception as e:
            progress_logger.update_progress_step_status("service_discovery", StepStatus.ERROR)

            progress_logger.log_new_progress_step("delete_config_bundle", "Revert changes")
            delete_config_bundle(
                tree,
                BundleId(bundle_id),
                acting_user=user,
                user_permissions=user_permissions,
                pprint_value=active_config.wato_pprint_config,
                debug=active_config.debug,
                pending_changes=pending_changes,
            )
            progress_logger.update_progress_step_status(
                "delete_config_bundle", StepStatus.COMPLETED
            )
            raise e

        progress_logger.update_progress_step_status("service_discovery", StepStatus.COMPLETED)

    # revert changes does not work correctly when a config sync to another site occurred
    # for consistency reasons we always prevent the user from reverting the changes
    pending_changes.add(
        Change(
            action_name="create-quick-setup",
            text=_("Created Quick Setup {bundle_id}").format(bundle_id=bundle_id),
            prevent_discard_changes=True,
            domains=[CORE],
        ),
        ChangeScope.all_activation_sites(),
    )

    return makeuri_contextless(
        request,
        [
            ("mode", "changelog"),
            ("origin", "quick_setup"),
            ("special_agent_name", special_agent_name),
        ],
        filename="wato.py",
    )


def _service_discovery_possible(
    site_id: SiteId, *, site_config: SiteConfiguration, debug: bool
) -> bool:
    if site_is_local(active_config.sites[site_id]):
        return True

    if not is_replication_enabled(site_config):
        return False

    remote_status = ReplicationStatusFetcher().fetch(
        [(site_id, remote_automation_config_from_site_config(site_config))], debug=debug
    )
    return remote_status[site_id].success


def _get_service_discovery_result(
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    debug: bool,
    host: Host,
    host_name: str,
    site_id: SiteId,
    use_git: bool,
    user_permission_config: UserPermissionSerializableConfig,
    pending_changes: PendingChanges,
) -> DiscoveryResult:
    if isinstance(automation_config, LocalAutomationConfig):
        job = ServiceDiscoveryBackgroundJob(HostName(host_name))
        job.wait_for_completion()
        return job.get_result(debug=debug)

    snapshot = fetch_service_discovery_background_job_status(
        automation_config, host_name, debug=debug
    )
    if not snapshot.exists:
        raise Exception(
            _(
                "Could not find a running service discovery for host %(host_name)s on remote site %(site_id)s"
            )
            % {"host_name": host_name, "site_id": site_id}
        )
    while snapshot.is_active:
        time.sleep(0.5)
        snapshot = fetch_service_discovery_background_job_status(
            automation_config, host_name, debug=debug
        )
    # We need an extra round-trip to retrieve the check table from the remote site.
    # The job status polling above only returns metadata, not the discovery result.
    return get_check_table(
        host,
        DiscoveryAction.NONE,
        automation_config=automation_config,
        user_permission_config=user_permission_config,
        raise_errors=False,
        debug=debug,
        use_git=use_git,
        pending_changes=pending_changes,
    )


def _run_service_discovery(
    tree: FolderTree,
    host_name: str,
    site_id: SiteId,
    *,
    automation_config: LocalAutomationConfig | RemoteAutomationConfig,
    user_permission_config: UserPermissionSerializableConfig,
    pprint_value: bool,
    debug: bool,
    use_git: bool,
    pending_changes: PendingChanges,
) -> None:
    host = tree.load_host(HostName(host_name))
    # For remote sites this also implicitly syncs the pending changes to run the discovery
    get_check_table(
        host,
        DiscoveryAction.REFRESH,
        automation_config=automation_config,
        user_permission_config=user_permission_config,
        raise_errors=False,
        debug=debug,
        use_git=use_git,
        pending_changes=pending_changes,
    )
    perform_fix_all(
        discovery_result=_get_service_discovery_result(
            automation_config,
            debug,
            host,
            host_name,
            site_id,
            use_git,
            user_permission_config,
            pending_changes,
        ),
        host=host,
        raise_errors=False,
        automation_config=automation_config,
        user_permission_config=user_permission_config,
        pprint_value=pprint_value,
        debug=debug,
        use_git=use_git,
        pending_changes=pending_changes,
    )
