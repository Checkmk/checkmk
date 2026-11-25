#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="type-arg"

"""Modes for creating and editing hosts"""

import abc
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict
from typing import cast, Final, Literal, overload, override
from urllib.parse import unquote

import cmk.gui.watolib.sites as watolib_sites
import cmk.ruleset_matcher.tags
from cmk.automations.results import (
    DiagCmkAgentInput,
    DiagSnmpInput,
    PingHostCmd,
    PingHostInput,
    SnmpV3AuthProtocol,
    SnmpV3SecurityLevel,
)
from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.hostaddress import HostName, HostNameValidationError
from cmk.ccc.site import get_agent_receiver_port, omd_site, SiteId
from cmk.ccc.user import UserId
from cmk.ccc.version import Edition, omd_version
from cmk.gui import forms, user_sites
from cmk.gui.agent_commands import (
    baked_agents_available,
    get_agent_slideout,
    get_server_per_site,
)
from cmk.gui.breadcrumb import Breadcrumb
from cmk.gui.config import Config
from cmk.gui.exceptions import MKAuthException, MKUserError
from cmk.gui.htmllib.html import html
from cmk.gui.http import request
from cmk.gui.i18n import _
from cmk.gui.log import logger
from cmk.gui.logged_in import user
from cmk.gui.page_menu import (
    make_form_submit_link,
    make_simple_form_page_menu,
    make_simple_link,
    PageMenu,
    PageMenuDropdown,
    PageMenuEntry,
    PageMenuTopic,
)
from cmk.gui.pages import AjaxPage, PageContext, PageEndpoint, PageRegistry, PageResult
from cmk.gui.permissions import permission_registry
from cmk.gui.quick_setup.html import quick_setup_duplication_warning, quick_setup_locked_warning
from cmk.gui.search.matchers import MatchItemGeneratorRegistry
from cmk.gui.site_config import is_distributed_setup_remote_site, site_is_local
from cmk.gui.type_defs import ActionResult
from cmk.gui.user_sites import activation_sites
from cmk.gui.utils.loading_transition import LoadingTransition
from cmk.gui.utils.transaction_manager import transactions
from cmk.gui.valuespec import (
    DropdownChoice,
    FixedValue,
    HostAddress,
    Hostname,
    ListOfStrings,
    ValueSpec,
)
from cmk.gui.wato.pages.folders import ModeFolder
from cmk.gui.watolib import bakery
from cmk.gui.watolib.agent_registration import remove_tls_registration
from cmk.gui.watolib.attributes import SNMPCredentials as SNMPCredentialsVS
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.audit_log_url import make_object_audit_log_url
from cmk.gui.watolib.automations import (
    do_remote_automation,
    make_automation_config,
    remote_automation_config_from_site_config,
)
from cmk.gui.watolib.builtin_attributes import (
    HostAttributeIPv4Address,
    HostAttributeIPv6Address,
    HostAttributeSite,
)
from cmk.gui.watolib.check_mk_automations import (
    delete_hosts,
    diag_cmk_agent,
    diag_snmp,
    ping_host,
    update_dns_cache,
)
from cmk.gui.watolib.config_hostname import ConfigHostname
from cmk.gui.watolib.configuration_bundle_store import is_locked_by_config_bundle
from cmk.gui.watolib.host_attributes import (
    all_host_attributes,
    collect_attributes,
    HostAttributes,
)
from cmk.gui.watolib.host_match_item_generator import MatchItemGeneratorHosts
from cmk.gui.watolib.host_relations import relations_deletion_note
from cmk.gui.watolib.hosts_and_folders import (
    collect_all_hosts,
    folder_from_request,
    FolderTree,
    Host,
    host_url_resolver,
    make_folder_tree,
    strip_hostname_whitespace_chars,
    validate_all_hosts,
)
from cmk.gui.watolib.mode import mode_url, ModeRegistry, redirect, WatoMode
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.gui.watolib.sidebar_reload import sidebar_reload_change_hook
from cmk.gui.watolib.tls_registration_help import remove_tls_registration_help
from cmk.livestatus_client import SiteConfigurations
from cmk.shared_typing.mode_host import (
    AgentInstallCmds,
    AgentRegistrationCmds,
    AgentSlideout,
    AgentStatusCmds,
    CommandPlaceholders,
    I18nPingHost,
    ModeHost,
    ModeHostAgentConnectionMode,
    ModeHostFormKeys,
    ModeHostServerPerSite,
    ModeHostSite,
    UnbakedFallback,
)
from cmk.utils.agent_registration import HostAgentConnectionMode, UUIDStore
from cmk.utils.paths import omd_root, uuid_lookup_dir
from cmk.web.utils.confirm_links import make_confirm_delete_link
from cmk.web.utils.csrf_token import check_csrf_token
from cmk.web.utils.flashed_messages import flash
from cmk.web.utils.icons import IconNames, StaticIcon
from cmk.web.utils.permission_verification import PermissionName
from cmk.web.utils.urls import makeactionuri, makeuri_contextless

from ._host_attributes import configure_attributes
from ._status_links import make_host_status_link


def register(
    mode_registry: ModeRegistry,
    page_registry: PageRegistry,
    match_item_generator_registry: MatchItemGeneratorRegistry,
) -> None:
    mode_registry.register(ModeEditHost)
    mode_registry.register(ModeCreateHost)
    mode_registry.register(ModeCreateCluster)
    page_registry.register(PageEndpoint("ajax_ping_host", PageAjaxPingHost()))
    page_registry.register(PageEndpoint("wato_ajax_diag_cmk_agent", PageAjaxDiagCmkAgent()))
    page_registry.register(PageEndpoint("wato_ajax_diag_snmp", PageAjaxDiagSnmp()))
    page_registry.register(
        PageEndpoint("wato_ajax_agent_receiver_port", PageAjaxAgentReceiverPort())
    )
    match_item_generator_registry.register(MatchItemGeneratorHosts("hosts", collect_all_hosts))


class UpdateDnsCacheLoadingContainer:
    """Class grouping the elements and logic to show a loading container when updating the
    site DNS cache.

    The different parts are spread at different locations, so we group them here for better
    maintainability (this is still not nice but accepted as we will migrate the page at some point)
    """

    a_tag_id = "update_site_dns_cache"
    div_load_container_id = "container_load_update_dns_container"

    @classmethod
    def render_load_container(cls) -> None:
        html.open_div(id=cls.div_load_container_id, style="display: none")
        html.show_message_by_msg_type(
            msg=_("Updating site DNS cache"),
            msg_type="waiting",
            flashed=True,
        )
        html.close_div()

    @classmethod
    def include_catch_link_script(cls) -> None:
        html.call_ts_function(
            function_name="show_element_on_click",
            arguments={
                "trigger_id": f"menu_suggestion_{cls.a_tag_id}",
                "target_id": cls.div_load_container_id,
            },
        )


class ABCHostMode(WatoMode, abc.ABC):
    VAR_HOST: Final = "host"

    @classmethod
    @override
    def parent_mode(cls) -> type[WatoMode] | None:
        return ModeFolder

    @abc.abstractmethod
    def _init_host(self) -> Host: ...

    def __init__(self, edition: Edition, ctx: PageContext) -> None:
        self._tree = make_folder_tree(ctx.config)
        self._host = self._init_host()
        self._mode: Literal["edit", "new", "clone", "prefill"] = "edit"
        super().__init__(edition, ctx)

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        menu = make_simple_form_page_menu(_("Host"), breadcrumb)
        menu.dropdowns.insert(
            0,
            PageMenuDropdown(
                name="save",
                title=_("Host"),
                topics=[
                    self._page_menu_save_topic(),
                ],
            ),
        )
        return menu

    def _page_menu_save_topic(self) -> PageMenuTopic:
        return PageMenuTopic(
            title=_("Save this host and go to"),
            entries=list(self._page_menu_save_entries()),
        )

    def _page_menu_save_entries(self) -> Iterator[PageMenuEntry]:
        try:
            host_name = request.get_ascii_input(self.VAR_HOST)
        except MKUserError:
            host_name = None
        if folder_from_request(
            self._tree,
            request.var("folder"),
            host_name,
        ).locked_hosts():
            return

        yield PageMenuEntry(
            title=_("Save & edit"),
            icon_name=StaticIcon(IconNames.save),
            item=make_form_submit_link(form_name="edit_host", button_name="save_and_edit"),
        )

        yield PageMenuEntry(
            title=_("Save & run service discovery"),
            shortcut_title=_("Save & run service discovery"),
            icon_name=StaticIcon(IconNames.save_to_services),
            item=make_form_submit_link(form_name="edit_host", button_name="_save"),
            is_shortcut=True,
            is_suggested=True,
            css_classes=["submit"],
        )

        yield PageMenuEntry(
            title=_("Save & view folder"),
            icon_name=StaticIcon(IconNames.save_to_folder),
            item=make_form_submit_link(form_name="edit_host", button_name="go_to_folder"),
            is_shortcut=True,
            is_suggested=True,
        )

        if not self._is_cluster():
            yield PageMenuEntry(
                title=_("Save & run connection tests"),
                icon_name=StaticIcon(IconNames.connection_tests),
                item=make_form_submit_link(form_name="edit_host", button_name="diag_host"),
                is_shortcut=True,
                is_suggested=True,
            )

    def _is_cluster(self) -> bool:
        return self._host.is_cluster()

    def _get_cluster_nodes(
        self,
        tree: FolderTree,
        attributes: HostAttributes,
    ) -> Sequence[HostName] | None:
        if not self._is_cluster():
            return None

        cluster_nodes_str = self._vs_cluster_nodes().from_html_vars("nodes")
        self._vs_cluster_nodes().validate_value(cluster_nodes_str, "nodes")
        if len(cluster_nodes_str) < 1:
            raise MKUserError("nodes_0", _("The cluster must have at least one node"))

        cluster_nodes = [HostName(node) for node in cluster_nodes_str]

        # Fake a cluster host in order to get calculated tag groups via effective attributes...
        cluster_computed_datasources = cmk.ruleset_matcher.tags.compute_datasources(
            Host(
                folder_from_request(
                    tree, request.var("folder"), request.get_ascii_input(self.VAR_HOST)
                ),
                self._host.name(),
                attributes,
                [],
            ).tag_groups()
        )

        for nr, cluster_node in enumerate(cluster_nodes):
            if cluster_node == self._host.name():
                raise MKUserError("nodes_%d" % nr, _("The cluster cannot be a node of itself"))

            if not tree.host_exists(cluster_node):
                raise MKUserError(
                    "nodes_%d" % nr,
                    _(
                        "The node <b>%(cluster_node)s</b> does not exist "
                        "(must be a host that is configured via Setup)"
                    )
                    % {"cluster_node": cluster_node},
                )

            node_computed_datasources = cmk.ruleset_matcher.tags.compute_datasources(
                tree.load_host(cluster_node).tag_groups()
            )

            if datasource_differences := cluster_computed_datasources.get_differences_to(
                node_computed_datasources
            ):
                raise MKUserError(
                    "nodes_%d" % nr,
                    _("Cluster and nodes must have the same data source. ")
                    + self._format_datasource_differences(cluster_node, datasource_differences),
                )

        return cluster_nodes

    def _format_datasource_differences(
        self,
        node_name: str,
        differences: cmk.ruleset_matcher.tags.DataSourceDifferences,
    ) -> str:
        def _get_is_or_is_not(is_ds: bool) -> str:
            return _("is") if is_ds else _("is <b>not</b>")

        return _(
            "The cluster %(cluster_status)s while the node <b>%(node_name)s</b> %(node_status)s"
        ) % {
            "cluster_status": ", ".join(
                [
                    f"{_get_is_or_is_not(diff_ds.myself_is)} '{diff_ds.name}'"
                    for diff_ds in differences
                ]
            ),
            "node_name": node_name,
            "node_status": ", ".join(
                [
                    f"{_get_is_or_is_not(diff_ds.other_is)} '{diff_ds.name}'"
                    for diff_ds in differences
                ]
            ),
        }

    # TODO: Extract cluster specific parts from this method
    @override
    def page(self, config: Config) -> None:
        # Show outcome of host validation. Do not validate new hosts
        errors = None
        tree = self._tree
        if self._mode == "edit":
            errors = (
                validate_all_hosts(tree, [self._host.name()]).get(self._host.name(), [])
                + self._host.validation_errors()
            )

        if errors:
            html.open_div(class_="info")
            html.open_table(class_="validationerror", boder="0", cellspacing="0", cellpadding="0")
            html.open_tr()

            html.open_td(class_="img")
            html.static_icon(StaticIcon(IconNames.validation_error))
            html.close_td()

            html.open_td()
            html.open_p()
            html.h3(_("Warning: This host has an invalid configuration!"))
            html.open_ul()
            for error in errors:
                html.li(error)
            html.close_ul()
            html.close_p()

            if html.form_submitted():
                html.br()
                html.b(_("Your changes have been saved nevertheless."))
            html.close_td()

            html.close_tr()
            html.close_table()
            html.close_div()

        lock_message = ""
        try:
            host_name = request.get_ascii_input(self.VAR_HOST)
        except MKUserError:
            host_name = None
        folder = folder_from_request(tree, request.var("folder"), host_name)
        if tree.host_exists(self._host.name()):
            all_agents_url = self._host.folder().url(
                [("mode", "agent_of_host"), ("host", self._host.name())]
            )
        else:
            all_agents_url = folder.url([("mode", "agents")])
        locked_hosts = folder.locked_hosts()
        if locked_hosts:
            if locked_hosts is True:
                lock_message = _("Host attributes locked (you cannot edit this host)")
            elif isinstance(locked_hosts, str):
                lock_message = locked_hosts
        if lock_message:
            html.div(lock_message, class_="info")

        self._page_form_quick_setup_warning()

        host_name_attribute_key: Final[str] = "host"
        form_name: Final[str] = "edit_host"
        version = ".".join(omd_version(omd_root).split(".")[:-1])
        hostname = self._host.name()
        bakery_available = baked_agents_available(user, permission_registry)
        html.vue_component(
            component_name="cmk-mode-host",
            data=asdict(
                ModeHost(
                    i18n_ping_host=I18nPingHost(
                        loading=_("Loading"),
                        error_host_not_dns_resolvable=_(
                            "Cannot resolve DNS. Enter a DNS-resolvable host name, an IP address "
                            "or set 'No IP' in the 'Network address' section."
                        ),
                        success_host_dns_resolvable=_("Name is DNS-resolvable"),
                        error_ip_not_pingable=_(
                            "Failed to ping the IP address. This could be due to an invalid IP, "
                            "network issues, or firewall restrictions."
                        ),
                        success_ip_pingable=_("Successfully pinged IP address"),
                    ),
                    form_keys=ModeHostFormKeys(
                        form=form_name,
                        host_name=host_name_attribute_key,
                        ipv4_address=HostAttributeIPv4Address().name(),
                        ipv6_address=HostAttributeIPv6Address().name(),
                        site=HostAttributeSite().name(),
                        relay="relay",
                        ip_address_family="tag_address_family",
                        cmk_agent_connection="cmk_agent_connection",
                        tag_agent="tag_agent",
                        tag_snmp_ds="tag_snmp_ds",
                        snmp_community="snmp_community",
                        cb_change="cb_host_change"
                        if not self._is_cluster()
                        else "cb_cluster_change",
                    ),
                    sites=[
                        ModeHostSite(
                            id_hash=DropdownChoice.option_id(site_id),
                            site_id=site_id,
                        )
                        for site_id, _site_name in user_sites.get_activation_site_choices(
                            config.sites
                        )
                    ],
                    default_relay_id_hash=DropdownChoice.option_id(""),
                    # Must match the "no relay" label rendered by the relay host attribute
                    # (cmk/gui/nonfree/ultimate/relay/watolib/attributes.py); PingHost.vue
                    # and AgentConnectionTest.vue match the inherited-default text against it.
                    no_relay_label=_("No Relay"),
                    server_per_site=get_server_per_site(config, ModeHostServerPerSite),
                    agent_connection_modes=[
                        ModeHostAgentConnectionMode(
                            id_hash=DropdownChoice.option_id(mode.value),
                            mode=mode.value,
                        )
                        for mode in HostAgentConnectionMode
                    ],
                    agent_slideout=get_agent_slideout(
                        hostname=hostname,
                        save_host=self._mode in ["new", "prefill", "clone"],
                        host_exists=tree.host_exists(self._host.name()),
                        all_agents_url=all_agents_url,
                        user_settings_url=makeuri_contextless(
                            request=request,
                            vars_=[("mode", "edit_user"), ("edit", "agent_registration")],
                        ),
                        agent_slideout_cls=AgentSlideout,
                        agent_install_cls=AgentInstallCmds,
                        agent_registration_cls=AgentRegistrationCmds,
                        agent_status_cls=AgentStatusCmds,
                        command_placeholders_cls=CommandPlaceholders,
                        unbaked_fallback_cls=UnbakedFallback,
                        version=version,
                        baked_agents_available=bakery_available,
                    ),
                    host_name=hostname,
                    is_registered=(
                        UUIDStore(uuid_lookup_dir).get(self._host.name()) is not None
                        if self._mode == "edit"
                        else False
                    ),
                    may_diag_host=user.may("wato.diag_host"),
                )
            ),
        )
        UpdateDnsCacheLoadingContainer.render_load_container()

        with html.form_context(form_name, method="POST"):
            html.prevent_password_auto_completion()

            basic_attributes: list[tuple[str, ValueSpec, object]] = [
                # attribute name, valuepec, default value
                (host_name_attribute_key, self._vs_host_name(), self._host.name()),
            ]

            if self._is_cluster():
                nodes = self._host.cluster_nodes()
                assert nodes is not None
                basic_attributes += [
                    # attribute name, valuepec, default value
                    ("nodes", self._vs_cluster_nodes(), nodes),
                ]
            try:
                host_name = request.get_ascii_input(self.VAR_HOST)
            except MKUserError:
                host_name = None
            configure_attributes(
                all_host_attributes(config.wato_host_attrs, config.tags.get_tag_groups_by_topic()),
                new=self._mode != "edit",
                hosts={self._host.name(): self._host} if self._mode != "new" else {},
                for_what="host" if not self._is_cluster() else "cluster",
                parent=folder_from_request(tree, request.var("folder"), host_name),
                basic_attributes=basic_attributes,
                aux_tags_by_tag=config.tags.get_aux_tags_by_tag(),
                config=config,
            )

            if self._mode != "edit":
                html.set_focus(host_name_attribute_key)

            forms.end()
            html.hidden_fields()

    def _page_form_quick_setup_warning(self) -> None:
        if (
            (locked_by := self._host.locked_by())
            and is_locked_by_config_bundle(locked_by)
            and request.get_ascii_input("mode") != "edit_configuration_bundle"
        ):
            quick_setup_locked_warning(locked_by, "host")

    def _vs_cluster_nodes(self) -> ListOfStrings:
        return ListOfStrings(
            title=_("Nodes"),
            valuespec=ConfigHostname(),  # type: ignore[arg-type]  # should be Valuespec[str]
            orientation="horizontal",
            help=_(
                "Enter the host names of the cluster nodes. These hosts must be present in Setup."
            ),
        )

    @abc.abstractmethod
    def _vs_host_name(self) -> ValueSpec:
        raise NotImplementedError


# TODO: Split this into two classes ModeEditHost / ModeEditCluster. The problem with this is that
# we simply don't know whether or not a cluster or regular host is about to be edited. The GUI code
# simply wants to link to the "host edit page". We could try to use some factory to decide this when
# the edit_host mode is called.
class ModeEditHost(ABCHostMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "edit_host"

    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["hosts"]

    @override
    def ensure_permissions(self) -> None:
        super().ensure_permissions()
        self._host.permissions.need_permission("read", user)

    @overload
    @classmethod
    def mode_url(cls, *, host: str) -> str: ...

    @overload
    @classmethod
    def mode_url(cls, **kwargs: str) -> str: ...

    @classmethod
    @override
    def mode_url(cls, **kwargs: str) -> str:
        return super().mode_url(**kwargs)

    @override
    def _breadcrumb_url(self) -> str:
        return self.mode_url(host=self._host.name())

    @classmethod
    def set_vars(cls, host: HostName) -> None:
        request.set_var(cls.VAR_HOST, host)

    @property
    def host(self) -> Host:
        return self._host

    @override
    def _init_host(self) -> Host:
        hostname = request.get_validated_type_input_mandatory(HostName, self.VAR_HOST)
        folder = folder_from_request(self._tree, request.var("folder"), hostname)
        if not folder.has_host(hostname):
            raise MKUserError(self.VAR_HOST, _("You called this page with an invalid host name."))
        return folder.load_host(hostname)

    @override
    def title(self) -> str:
        return _("Properties of host") + " " + self._host.name()

    @override
    def page(self, config: Config) -> None:
        super().page(config)
        UpdateDnsCacheLoadingContainer.include_catch_link_script()

    @override
    def page_menu(self, config: Config, breadcrumb: Breadcrumb) -> PageMenu:
        return PageMenu(
            dropdowns=[
                PageMenuDropdown(
                    name="host",
                    title=_("Host"),
                    topics=[
                        self._page_menu_save_topic(),
                        PageMenuTopic(
                            title=_("For this host"),
                            entries=list(page_menu_host_entries(self.name(), self._host)),
                        ),
                        PageMenuTopic(
                            title=_("For all hosts on site %(site_id)s")
                            % {"site_id": self._host.site_id()},
                            entries=list(
                                page_menu_all_hosts_entries(
                                    self._should_use_dns_cache(config.sites)
                                )
                            ),
                        ),
                    ],
                ),
            ],
            breadcrumb=breadcrumb,
        )

    @override
    def action(self, config: Config) -> ActionResult:
        tree = self._tree
        folder = folder_from_request(
            tree, request.var("folder"), request.get_ascii_input(self.VAR_HOST)
        )
        if not transactions.check_transaction(request):
            return redirect(mode_url("folder", folder=folder.path()))

        if request.var("_update_dns_cache") and self._should_use_dns_cache(config.sites):
            user.need_permission("wato.update_dns_cache")
            update_dns_cache_result = update_dns_cache(
                automation_config=make_automation_config(config.sites[self._host.site_id()]),
                debug=config.debug,
            )
            n = update_dns_cache_result.n_updated
            infotext = (
                _("Site DNS cache is already up to date.")
                if n == 0
                else _("Site DNS cache updated for 1 host.")
                if n == 1
                else _("Site DNS cache updated for %(n)d hosts.") % {"n": n}
            )
            flash(infotext)

            if update_dns_cache_result.failed_hosts:
                failed_hosts = update_dns_cache_result.failed_hosts
                display_limit = 5

                if len(failed_hosts) <= display_limit:
                    hosts_display = ", ".join([str(h) for h in failed_hosts])
                else:
                    hosts_display = ", ".join([str(h) for h in failed_hosts[:display_limit]])
                    remaining = len(failed_hosts) - display_limit
                    hosts_display += _(", +%(remaining)d more") % {"remaining": remaining}

                failed_warning_message = _(
                    "<b>Lookup IPv4 addresses of %(count)d hosts failed.</b><br>"
                    "Monitoring for these hosts may be incomplete.<br><br>"
                    "<b>Affected hosts:</b> %(hosts_display)s"
                ) % {"count": len(failed_hosts), "hosts_display": hosts_display}

                flash(failed_warning_message, msg_type="warning")
            return None

        if request.var("delete"):  # Delete this host
            folder.delete_hosts(
                [self._host.name()],
                automation=delete_hosts,
                pprint_value=config.wato_pprint_config,
                debug=config.debug,
                pending_changes=_pending_changes(
                    config=config, local_site=omd_site(), acting_user=user.id
                ),
                acting_user=user,
            )
            return redirect(mode_url("folder", folder=folder.path()))

        if request.var("_remove_tls_registration"):
            remove_tls_registration(
                [
                    (
                        make_automation_config(config.sites[self._host.site_id()]),
                        [self._host.name()],
                    )
                ],
                debug=config.debug,
            )
            return None

        host = tree.host(self._host.name())
        if host is None:
            flash(f"Host {self._host.name()} could not be found.")
            return None

        attributes = collect_attributes(
            all_host_attributes(config.wato_host_attrs, config.tags.get_tag_groups_by_topic()),
            "host" if not self._is_cluster() else "cluster",
            new=False,
            validation_config=config,
            stored=host.attributes,
        )

        host.edit(
            attributes,
            self._get_cluster_nodes(tree, attributes),
            pprint_value=config.wato_pprint_config,
            pending_changes=_pending_changes(
                config=config, local_site=omd_site(), acting_user=user.id
            ),
            acting_user=user,
        )
        self._host = folder.load_host(self._host.name())

        if request.var("_save"):
            return redirect(mode_url("inventory", folder=folder.path(), host=self._host.name()))
        if request.var("diag_host"):
            return redirect(
                mode_url(
                    "diag_host", folder=folder.path(), host=self._host.name(), _start_on_load="1"
                )
            )
        if request.var("go_to_folder"):
            return redirect(mode_url("folder", folder=folder.path()))

        return redirect(mode_url("edit_host", folder=folder.path(), host=self._host.name()))

    def _should_use_dns_cache(self, site_configs: SiteConfigurations) -> bool:
        site = self._host.effective_attributes()["site"]
        return watolib_sites.get_effective_global_setting(
            site,
            is_distributed_setup_remote_site(site_configs),
            "use_dns_cache",
        )

    @override
    def _vs_host_name(self) -> FixedValue:
        return FixedValue(
            value=self._host.name(),
            title=_("Host name"),
        )


def page_menu_all_hosts_entries(should_use_dns_cache: bool) -> Iterator[PageMenuEntry]:
    if should_use_dns_cache:
        yield PageMenuEntry(
            name=UpdateDnsCacheLoadingContainer.a_tag_id,
            title=_("Update DNS cache"),
            icon_name=StaticIcon(IconNames.update),
            item=make_simple_link(
                makeactionuri(request, transactions.get(), [("_update_dns_cache", "1")])
            ),
            shortcut_title=_("Update site DNS cache"),
            is_shortcut=True,
            is_suggested=True,
        )


def _host_page_menu_hook(host_name: HostName) -> Iterator[PageMenuEntry]:  # noqa: ARG001
    """Overridden in some editions to extend the page menu"""
    yield from []


def page_menu_host_entries(mode_name: str, host: Host) -> Iterator[PageMenuEntry]:
    if mode_name != "edit_host":
        yield PageMenuEntry(
            title=_("Properties"),
            icon_name=StaticIcon(IconNames.edit),
            item=make_simple_link(
                host.folder().url([("mode", "edit_host"), (ABCHostMode.VAR_HOST, host.name())])
            ),
        )

    if mode_name != "inventory":
        yield PageMenuEntry(
            title=_("Run service discovery"),
            icon_name=StaticIcon(IconNames.services),
            item=make_simple_link(
                host.folder().url([("mode", "inventory"), (ABCHostMode.VAR_HOST, host.name())])
            ),
        )

    if mode_name != "diag_host" and not host.is_cluster():
        yield PageMenuEntry(
            title=_("Test connection"),
            icon_name=StaticIcon(IconNames.analysis),
            item=make_simple_link(
                host.folder().url([("mode", "diag_host"), (ABCHostMode.VAR_HOST, host.name())])
            ),
        )

    yield PageMenuEntry(
        title=_("Test notifications"),
        icon_name=StaticIcon(IconNames.analysis),
        item=make_simple_link(
            makeuri_contextless(
                request,
                [
                    ("mode", "test_notifications"),
                    ("host_name", host.name()),
                ],
                filename="wato.py",
            )
        ),
    )

    if mode_name != "object_parameters" and user.may("wato.rulesets"):
        yield PageMenuEntry(
            title=_("Effective parameters"),
            icon_name=StaticIcon(IconNames.rulesets),
            item=make_simple_link(
                host.folder().url(
                    [("mode", "object_parameters"), (ABCHostMode.VAR_HOST, host.name())],
                ),
                transition=LoadingTransition.catalog,
            ),
        )

    if mode_name == "object_parameters" or mode_name == "edit_host" and user.may("wato.rulesets"):
        yield PageMenuEntry(
            title=_("Rules"),
            icon_name=StaticIcon(IconNames.rulesets),
            item=make_simple_link(
                makeuri_contextless(
                    request,
                    [
                        ("mode", "rule_search"),
                        ("filled_in", "search"),
                        ("search_p_ruleset_deprecated", "OFF"),
                        ("search_p_rule_host_list_USE", "ON"),
                        ("search_p_rule_host_list", host.name()),
                    ],
                    filename="wato.py",
                )
            ),
        )

    yield make_host_status_link(host.folder().tree, host_name=host.name(), view_name="hoststatus")

    if user.may("wato.rulesets") and host.is_cluster():
        yield PageMenuEntry(
            title=_("Clustered services"),
            icon_name=StaticIcon(IconNames.rulesets),
            item=make_simple_link(
                host.folder().url([("mode", "edit_ruleset"), ("varname", "clustered_services")])
            ),
        )

    yield from _host_page_menu_hook(host.name())

    if mode_name == "edit_host" and not host.locked():
        locked_by_quick_setup = is_locked_by_config_bundle(host.locked_by())
        if user.may("wato.rename_hosts") and not locked_by_quick_setup:
            yield PageMenuEntry(
                title=_("Rename"),
                icon_name=StaticIcon(IconNames.rename_host),
                item=make_simple_link(
                    host.folder().url(
                        [("mode", "rename_host"), (ABCHostMode.VAR_HOST, host.name())],
                    )
                ),
            )

        if user.may("wato.manage_hosts") and user.may("wato.clone_hosts"):
            yield PageMenuEntry(
                title=_("Clone"),
                icon_name=StaticIcon(IconNames.insert),
                item=make_simple_link(host.clone_url()),
            )

        if not locked_by_quick_setup:
            yield PageMenuEntry(
                title=_("Delete"),
                icon_name=StaticIcon(IconNames.delete),
                item=make_simple_link(
                    make_confirm_delete_link(
                        i18n=_,
                        url=makeactionuri(request, transactions.get(), [("delete", "1")]),
                        title=_("Delete host"),
                        suffix=host.name(),
                        message=relations_deletion_note(
                            host, host_url_resolver(host.folder().tree, user)
                        ),
                    )
                ),
            )

        if user.may("wato.auditlog"):
            yield PageMenuEntry(
                title=_("Audit log"),
                icon_name=StaticIcon(IconNames.auditlog),
                item=make_simple_link(make_object_audit_log_url(host.object_ref())),
            )

        if user.may("wato.manage_hosts"):
            yield PageMenuEntry(
                title=_("Remove TLS registration"),
                icon_name=StaticIcon(IconNames.tls, emblem="remove"),
                item=make_simple_link(
                    make_confirm_delete_link(
                        i18n=_,
                        url=makeactionuri(
                            request, transactions.get(), [("_remove_tls_registration", "1")]
                        ),
                        title=_("Remove TLS registration"),
                        message=remove_tls_registration_help(),
                        confirm_button=_("Remove"),
                        warning=True,
                    )
                ),
            )


class CreateHostMode(ABCHostMode):
    @staticmethod
    @override
    def static_permissions() -> Collection[PermissionName]:
        return ["hosts", "manage_hosts"]

    @override
    def ensure_permissions(self) -> None:
        super().ensure_permissions()
        if self._mode == "clone" and not user.may("wato.clone_hosts"):
            raise MKAuthException(_("Sorry, you are not allowed to clone hosts."))

    @classmethod
    @abc.abstractmethod
    def _init_new_host_object(cls, tree: FolderTree) -> Host:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def _host_type_name(cls) -> str:
        raise NotImplementedError

    @classmethod
    @abc.abstractmethod
    def _verify_host_type(cls, host: Host) -> None:
        raise NotImplementedError

    @override
    def _from_vars(self) -> None:
        if request.var("clone"):
            self._mode = "clone"
        elif request.var("prefill"):
            self._mode = "prefill"
        else:
            self._mode = "new"

    @override
    def _init_host(self) -> Host:
        self._clone_source: Host | None = None
        clone_source_name = request.get_ascii_input("clone")
        if not clone_source_name:
            return self._init_new_host_object(self._tree)

        folder = folder_from_request(
            self._tree, request.var("folder"), request.get_ascii_input(self.VAR_HOST)
        )
        if not folder.has_host(HostName(clone_source_name)):
            raise MKUserError(self.VAR_HOST, _("You called this page with an invalid host name."))

        self._clone_source = folder.load_host(HostName(clone_source_name))

        # Used to render the form with the cloned hosts attributes. On form submissions this will
        # be overridden by the action method.
        host = Host(
            folder=folder,
            host_name=self._clone_source.name(),
            attributes=self._clone_source.clone_attributes(),
            cluster_nodes=(
                list(nodes) if (nodes := self._clone_source.cluster_nodes()) is not None else None
            ),
        )
        self._verify_host_type(host)
        return host

    @override
    def action(self, config: Config) -> ActionResult:
        if not transactions.transaction_valid(request):
            return redirect(mode_url("folder"))

        tree = self._tree
        attributes = collect_attributes(
            all_host_attributes(config.wato_host_attrs, config.tags.get_tag_groups_by_topic()),
            self._host_type_name(),
            new=True,
            validation_config=config,
        )
        cluster_nodes = self._get_cluster_nodes(tree, attributes)
        try:
            hostname = strip_hostname_whitespace_chars(
                request.get_ascii_input_mandatory(self.VAR_HOST)
            )
            hostname = HostName(hostname)
        except MKUserError, ValueError:
            hostname = HostName("")

        Hostname().validate_value(request.get_ascii_input_mandatory(self.VAR_HOST), self.VAR_HOST)

        folder = folder_from_request(tree, request.var("folder"), hostname)
        if transactions.check_transaction(request):
            folder.create_hosts(
                [(hostname, attributes, cluster_nodes)],
                pprint_value=config.wato_pprint_config,
                pending_changes=_pending_changes(
                    config=config, local_site=omd_site(), acting_user=user.id
                ),
                acting_user=user,
            )

        self._host = folder.load_host(hostname)
        bakery.try_bake_agents_for_hosts([hostname], debug=config.debug)

        inventory_url = self._host.folder().url(
            [
                ("mode", "inventory"),
                ("host", self._host.name()),
                ("_scan", "1"),
            ],
        )

        create_msg = (
            None
            if self._host.is_ping_host()
            else (
                _(
                    "Successfully created the host. Now you should do a "
                    '<a href="%(inventory_url)s">service discovery</a> in order to auto-configure '
                    "all services to be checked on this host."
                )
                % {"inventory_url": inventory_url}
            )
        )

        if request.var("_save"):
            return redirect(inventory_url)

        if create_msg:
            flash(create_msg)

        if request.var("diag_host"):
            return redirect(
                mode_url("diag_host", folder=folder.path(), host=self._host.name(), _try="1")
            )

        if request.var("go_to_folder"):
            return redirect(mode_url("folder", folder=folder.path()))

        return redirect(mode_url("edit_host", folder=folder.path(), host=self._host.name()))

    @override
    def _page_form_quick_setup_warning(self) -> None:
        if (
            self._clone_source
            and (locked_by := self._clone_source.locked_by())
            and is_locked_by_config_bundle(locked_by)
        ):
            quick_setup_duplication_warning(locked_by, "host")

    @override
    def _vs_host_name(self) -> ValueSpec:
        return Hostname(
            title=_("Host name"),
        )


class ModeCreateHost(CreateHostMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "newhost"

    @override
    def title(self) -> str:
        if self._mode == "clone":
            return _("Create clone of %(host_name)s") % {"host_name": self._host.name()}
        return _("Add host")

    @classmethod
    @override
    def _init_new_host_object(cls, tree: FolderTree) -> Host:
        try:
            host_name = strip_hostname_whitespace_chars(
                request.get_ascii_input_mandatory(cls.VAR_HOST)
            )
            host_name = HostName(host_name)
        except MKUserError, ValueError:
            host_name = HostName("")
        if prefill := request.get_ascii_input("prefill"):
            match prefill:  # type: ignore[exhaustive-match]
                case "snmp":
                    attributes = HostAttributes(
                        tag_snmp_ds="snmp-v2",
                        tag_agent="no-agent",
                        snmp_community="",
                    )
                    if relay_id := request.get_str_input("relayid"):
                        attributes["relay"] = relay_id
                    return Host(
                        folder=folder_from_request(tree, request.var("folder"), host_name),
                        host_name=host_name,
                        attributes=attributes,
                        cluster_nodes=None,
                    )
                case "relay":
                    return Host(
                        folder=folder_from_request(tree, request.var("folder"), host_name),
                        host_name=host_name,
                        attributes=HostAttributes(
                            relay=request.get_str_input_mandatory("relayid"),
                        ),
                        cluster_nodes=None,
                    )
        return Host(
            folder=folder_from_request(tree, request.var("folder"), host_name),
            host_name=host_name,
            attributes={},
            cluster_nodes=None,
        )

    @classmethod
    @override
    def _host_type_name(cls) -> str:
        return "host"

    @classmethod
    @override
    def _verify_host_type(cls, host: Host) -> None:
        if host.is_cluster():
            raise MKGeneralException(_("Can not clone a cluster host as regular host"))


class ModeCreateCluster(CreateHostMode):
    @classmethod
    @override
    def name(cls) -> str:
        return "newcluster"

    @override
    def _is_cluster(self) -> bool:
        return True

    @override
    def title(self) -> str:
        if self._mode == "clone":
            return _("Create clone of %(host_name)s") % {"host_name": self._host.name()}
        return _("Create cluster")

    @classmethod
    @override
    def _init_new_host_object(cls, tree: FolderTree) -> Host:
        try:
            host_name = strip_hostname_whitespace_chars(
                request.get_ascii_input_mandatory(cls.VAR_HOST)
            )
            host_name = HostName(host_name)
        except MKUserError, HostNameValidationError:
            host_name = HostName("")
        return Host(
            folder=folder_from_request(tree, request.var("folder"), host_name),
            host_name=host_name,
            attributes={},
            cluster_nodes=[],
        )

    @classmethod
    @override
    def _host_type_name(cls) -> str:
        return "cluster"

    @classmethod
    @override
    def _verify_host_type(cls, host: Host) -> None:
        if not host.is_cluster():
            raise MKGeneralException(_("Can not clone a regular host as cluster host"))


def _need_diag_host_permission(ctx: PageContext) -> None:
    check_csrf_token(ctx.session, ctx.request, i18n=_)
    if not user.may("wato.diag_host"):
        raise MKAuthException(_("You are not permitted to perform this action."))


def _need_read_permission_if_host_exists(config: Config, host_name: object) -> None:
    with suppress(ValueError):
        if isinstance(host_name, str) and (
            host := make_folder_tree(config).host(HostName(host_name))
        ):
            host.permissions.need_permission("read", user)


class _SiteAjaxPage(AjaxPage):
    @staticmethod
    def _unknown_site_error(ctx: PageContext, site_id: SiteId) -> str | None:
        if site_id in ctx.config.sites:
            return None
        return _("Unknown site: %(site)s") % {"site": site_id}

    @staticmethod
    def _requested_site(api_request: Mapping[str, object]) -> SiteId:
        if not isinstance(site_id := api_request.get("site_id"), str) or not site_id:
            raise MKUserError("site_id", _("Please specify a site."))
        return SiteId(site_id)


class PageAjaxPingHost(_SiteAjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        _need_diag_host_permission(ctx)
        site_id = request.get_validated_type_input(SiteId, "site_id", deflt=omd_site())
        if (error := self._unknown_site_error(ctx, site_id)) is not None:
            return {"status_code": 99, "message": error}
        cmd = request.get_validated_type_input(PingHostCmd, "cmd", PingHostCmd.PING)
        ip_or_dns_name: HostName | str = unquote(
            request.get_ascii_input_mandatory("ip_or_dns_name")
        )

        if cmd == PingHostCmd.PING6 and ":" in ip_or_dns_name:
            if not HostAddress()._is_valid_ipv6_address(ip_or_dns_name):  # noqa: SLF001
                return {
                    "status_code": 99,
                    "message": "Not a valid IPv6 address.",
                }
        else:
            try:
                ip_or_dns_name = request.get_validated_type_input_mandatory(
                    HostName, "ip_or_dns_name"
                )
            except MKUserError as e:
                return {
                    "status_code": 99,
                    "message": str(e),
                }

        result = ping_host(
            automation_config=make_automation_config(ctx.config.sites[site_id]),
            ping_host_input=PingHostInput(
                ip_or_dns_name=unquote(ip_or_dns_name),
                base_cmd=cmd,
            ),
            debug=ctx.config.debug,
        )
        return {
            "status_code": result.return_code,
            "message": result.response,
        }


class PageAjaxDiagCmkAgent(_SiteAjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        _need_diag_host_permission(ctx)
        api_request = ctx.request.get_request()
        _need_read_permission_if_host_exists(ctx.config, api_request.get("host_name"))
        site_id = self._requested_site(api_request)
        if (error := self._unknown_site_error(ctx, site_id)) is not None:
            return {"status_code": 99, "output": error}
        result = diag_cmk_agent(
            automation_config=make_automation_config(ctx.config.sites[site_id]),
            diag_cmk_agent_input=DiagCmkAgentInput(
                host_name=api_request["host_name"],
                ip_address=api_request["ipaddress"],
                address_family=api_request["address_family"],
                agent_port=api_request["agent_port"],
                timeout=api_request["timeout"],
            ),
            debug=ctx.config.debug,
        )

        return {
            "status_code": result.return_code,
            "output": result.response,
        }


class PageAjaxDiagSnmp(_SiteAjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        _need_diag_host_permission(ctx)
        api_request = ctx.request.get_request()
        _need_read_permission_if_host_exists(ctx.config, api_request.get("host_name"))
        site_id = self._requested_site(api_request)
        if (error := self._unknown_site_error(ctx, site_id)) is not None:
            return {"status_code": 99, "output": error}

        # Parse SNMP credentials from forwarded form fields using the ValueSpec
        snmp_community: str | None = None
        snmpv3_use: str | None = None
        snmpv3_auth_proto: str | None = None
        snmpv3_security_name: str | None = None
        snmpv3_security_password: str | None = None
        snmpv3_privacy_proto: str | None = None
        snmpv3_privacy_password: str | None = None

        try:
            credentials = SNMPCredentialsVS(
                default_value=None,
            ).from_html_vars("snmp_community")
        except Exception:
            logger.exception("Failed to parse SNMP credentials from form data")
            credentials = None

        if isinstance(credentials, str):
            snmp_community = credentials
        elif isinstance(credentials, tuple):
            if len(credentials) == 2:
                snmpv3_use = credentials[0]
                snmpv3_security_name = credentials[1]
            elif len(credentials) == 4:
                snmpv3_use = credentials[0]
                snmpv3_auth_proto = credentials[1]
                snmpv3_security_name = credentials[2]
                snmpv3_security_password = credentials[3]
            elif len(credentials) == 6:
                snmpv3_use = credentials[0]
                snmpv3_auth_proto = credentials[1]
                snmpv3_security_name = credentials[2]
                snmpv3_security_password = credentials[3]
                snmpv3_privacy_proto = credentials[4]
                snmpv3_privacy_password = credentials[5]

        result = diag_snmp(
            automation_config=make_automation_config(ctx.config.sites[site_id]),
            diag_snmp_input=DiagSnmpInput(
                host_name=HostName(api_request["host_name"]),
                ip_address=api_request.get("ipaddress", ""),
                address_family=api_request.get("address_family", "ip-v4-only"),
                snmp_version=api_request["snmp_version"],
                snmp_community=snmp_community,
                snmpv3_use=cast(SnmpV3SecurityLevel | None, snmpv3_use),
                snmpv3_auth_proto=cast(SnmpV3AuthProtocol | None, snmpv3_auth_proto),
                snmpv3_security_name=snmpv3_security_name,
                snmpv3_security_password=snmpv3_security_password,
                snmpv3_privacy_proto=snmpv3_privacy_proto,
                snmpv3_privacy_password=snmpv3_privacy_password,
                port=max(1, min(65535, int(api_request.get("port", "161")))),
                timeout=max(1, int(api_request.get("timeout", "5"))),
                retries=max(0, int(api_request.get("retries", "1"))),
            ),
            debug=ctx.config.debug,
        )

        return {
            "status_code": result.return_code,
            "output": result.response,
        }


class PageAjaxAgentReceiverPort(_SiteAjaxPage):
    @override
    def page(self, ctx: PageContext) -> PageResult:
        check_csrf_token(ctx.session, ctx.request, i18n=_)
        user.need_permission("wato.use")
        site_id = SiteId(ctx.request.get_str_input_mandatory("site_id"))
        if self._unknown_site_error(ctx, site_id) is not None:
            return {"port": get_agent_receiver_port(omd_root), "is_default": True}
        site_config = ctx.config.sites[site_id]
        if site_is_local(site_config):
            return {"port": get_agent_receiver_port(omd_root), "is_default": False}

        try:
            automation_config = remote_automation_config_from_site_config(site_config)
            result = do_remote_automation(
                automation_config,
                command="get-agent-receiver-port",
                vars_=[],
                debug=ctx.config.debug,
                timeout=5.0,
            )
            return {"port": int(result), "is_default": False}  # type: ignore[call-overload]
        except Exception:
            logger.debug(
                "Failed to get agent receiver port from site %(site_id)s, using default",
                {"site_id": site_id},
                exc_info=True,
            )
            return {"port": get_agent_receiver_port(omd_root), "is_default": True}


def _pending_changes(
    *,
    config: Config,
    local_site: SiteId,
    acting_user: UserId | None,
) -> PendingChanges:
    return PendingChanges(
        activation_sites=activation_sites(config.sites),
        local_site=local_site,
        acting_user=acting_user,
        store=PendingChangesStore(),
        hooks=(
            make_audit_log_change_hook(use_git=config.wato_use_git),
            sidebar_reload_change_hook,
            index_update_change_hook,
        ),
    )
