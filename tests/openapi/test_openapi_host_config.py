#!/usr/bin/env python3
# Copyright (C) 2020 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

# mypy: disable-error-code="explicit-any"

import contextlib
import datetime
from collections.abc import Iterator, Sequence
from http import HTTPStatus
from typing import Any, Literal
from unittest.mock import MagicMock

import pytest
import time_machine
from pytest_mock import MockerFixture

from cmk.automations.results import DeleteHostsResult
from cmk.ccc import version
from cmk.ccc.hostaddress import HostAddress, HostName
from cmk.ccc.site import omd_site, SiteId
from cmk.gui.config import active_config
from cmk.gui.exceptions import MKUserError
from cmk.gui.logged_in import LoggedInSuperUser, LoggedInUser, user
from cmk.gui.openapi.endpoints._common.host_attribute_schemas import (
    BaseHostAttribute,
    BaseHostTagGroup,
)
from cmk.gui.openapi.framework import APIVersion
from cmk.gui.type_defs import CustomHostAttrSpec
from cmk.gui.user_sites import activation_sites
from cmk.gui.utils.host_relations import RelationLink
from cmk.gui.utils.roles import UserPermissions
from cmk.gui.watolib.audit_log import make_audit_log_change_hook
from cmk.gui.watolib.configuration_bundle_store import BundleId, ConfigBundleStore
from cmk.gui.watolib.configuration_bundles import create_config_bundle, CreateBundleEntities
from cmk.gui.watolib.custom_attributes import CustomAttrSpecs, save_custom_attrs_to_mk_file
from cmk.gui.watolib.host_attributes import (
    BuiltInHostAttributes,
    BuiltInHostTagGroups,
    HostAttributes,
)
from cmk.gui.watolib.hosts_and_folders import Folder, FolderTree, Host, make_folder_tree
from cmk.gui.watolib.pending_changes import (
    index_update_change_hook,
    PendingChanges,
    PendingChangesStore,
)
from cmk.gui.watolib.sidebar_reload import sidebar_reload_change_hook
from cmk.ruleset_matcher.tags import BuiltinTagConfig
from cmk.utils import paths
from cmk.utils.global_ident_type import PROGRAM_ID_QUICK_SETUP
from tests.testlib.unit.gui.common_fixtures import make_default_config
from tests.testlib.unit.rest_api_client import (
    ClientRegistry,
    IF_MATCH_HEADER_OPTIONS,
    RestApiException,
)

EDITIONS_ULTIMATE_PLUS = {
    version.Edition.ULTIMATEMT,
    version.Edition.ULTIMATE,
    version.Edition.CLOUD,
}


def _field_errors(fields: dict[str, Any], field_name: str) -> list[dict[str, Any]]:
    """Validation error details for ``field_name`` from a REST API error response.

    ``fields`` is keyed by the dotted pydantic location; each value carries ``type``/``msg``/``loc``.
    Optional fields are modelled as ``<type> | ApiOmitted`` unions, so an invalid value also yields
    an ``is_instance_of`` error for the ``ApiOmitted`` branch - that noise is dropped here."""
    return [
        detail
        for detail in fields.values()
        if field_name in detail["loc"] and detail["type"] != "is_instance_of"
    ]


def _tree_from_disk() -> FolderTree:
    """A fresh view on the hosts and folders as currently stored on disk."""
    return make_folder_tree(make_default_config())


def _create_host_with_management_board(attributes: HostAttributes) -> None:
    """Management board attributes can no longer be set anew through the API, only where a host
    already has them - so these hosts are created the way they were before the deprecation."""
    config = make_default_config()
    acting_user = LoggedInSuperUser()
    make_folder_tree(config).root_folder().create_hosts(
        [(HostName("heute"), attributes, None)],
        pprint_value=False,
        pending_changes=PendingChanges(
            activation_sites=activation_sites(config.sites),
            local_site=omd_site(),
            acting_user=acting_user.id,
            store=PendingChangesStore(),
            hooks=(),
        ),
        acting_user=acting_user,
    )


@pytest.fixture()
def quick_setup_config_bundle() -> Iterator[tuple[BundleId, str]]:
    bundle_id = BundleId("bundle_id")
    program_id = PROGRAM_ID_QUICK_SETUP
    create_config_bundle(
        _tree_from_disk(),
        acting_user=user,
        bundle_id=bundle_id,
        bundle={
            "title": "bundle_title",
            "comment": "bundle_comment",
            "owned_by": "cmkadmin",
            "group": "bundle_group",
            "program_id": program_id,
        },
        entities=CreateBundleEntities(),
        user_permissions=UserPermissions({}, {}, {}, []),
        pprint_value=False,
        debug=False,
        pending_changes=PendingChanges(
            activation_sites=activation_sites(active_config.sites),
            local_site=omd_site(),
            acting_user=user.id,
            store=PendingChangesStore(),
            hooks=(
                make_audit_log_change_hook(use_git=False),
                sidebar_reload_change_hook,
                index_update_change_hook,
            ),
        ),
    )
    yield bundle_id, program_id
    store = ConfigBundleStore()
    all_bundles = store.load_for_modification()
    all_bundles.pop(bundle_id)
    store.save(all_bundles, pprint_value=False)


def test_openapi_missing_host(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.get("foobar", expect_ok=False)
    resp.assert_status_code(HTTPStatus.NOT_FOUND)
    assert resp.json["status"] == HTTPStatus.NOT_FOUND
    assert "not found" in str(resp.json).lower()


@pytest.mark.usefixtures("with_host")
def test_openapi_cluster_host(clients: ClientRegistry) -> None:
    clients.HostConfig.create(host_name="foobar")
    clients.HostConfig.create_cluster(host_name="bazfoo", nodes=["foobar"])
    clients.HostConfig.create(
        host_name="foobaz", attributes={"ipv6address": "xxx.myfritz.net"}
    ).assert_status_code(HTTPStatus.OK)

    clients.HostConfig.get("bazfoozle", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)
    clients.HostConfig.get("bazfoo")

    clients.HostConfig.edit_property(
        "bazfoo", "nodes", {"nodes": ["not_existing"]}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)
    clients.HostConfig.edit_property(
        "bazfoo", "nodes", {"nodes": ["example.com", "bazfoo"]}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    clients.HostConfig.edit_property(
        "bazfoo", "nodes", {"nodes": ["example.com"]}
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.get("bazfoo")
    assert resp.json["extensions"]["cluster_nodes"] == ["example.com"]


@pytest.mark.parametrize(
    "bake_agent,called",
    [
        (True, True),
        (False, False),
        (None, False),
    ],
)
def test_openapi_add_host_bake_agent_parameter(
    bake_agent: bool | None,
    called: bool,
    suppress_bake_agents_in_background: MagicMock,
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="foobar", bake_agent=bake_agent)

    if called:
        suppress_bake_agents_in_background.assert_called_once_with(["foobar"], debug=False)
    else:
        suppress_bake_agents_in_background.assert_not_called()


def test_openapi_add_host_bake_agent_rejected_without_feature(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.framework.model.restrict_features.is_option_enabled",
        lambda _omd_root, _option: False,
    )

    clients.HostConfig.create(
        host_name="foobar",
        bake_agent=True,
        expect_ok=False,
        api_version=APIVersion.UNSTABLE,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_add_host_with_attributes(clients: ClientRegistry) -> None:
    response = clients.HostConfig.create(
        host_name="foobar",
        attributes={
            "alias": "ALIAS",
            "locked_by": {
                "site_id": "site_id",
                "program_id": "dcd",
                "instance_id": "connection_id",
            },
            "locked_attributes": ["alias"],
        },
    ).assert_status_code(HTTPStatus.OK)

    api_attributes = response.json["extensions"]["attributes"]
    assert api_attributes["alias"] == "ALIAS"
    assert api_attributes["locked_by"] == {
        "instance_id": "connection_id",
        "program_id": "dcd",
        "site_id": "site_id",
    }
    assert api_attributes["locked_attributes"] == ["alias"]

    # Ensure that the attributes were stored as expected
    hosts_config = _tree_from_disk().root_folder()._load_hosts_file()  # noqa: SLF001
    assert hosts_config is not None
    assert hosts_config["host_attributes"]["foobar"]["locked_attributes"] == ["alias"]
    assert hosts_config["host_attributes"]["foobar"]["locked_by"] == (
        "site_id",
        "dcd",
        "connection_id",
    )


def test_openapi_bulk_add_hosts_with_attributes(clients: ClientRegistry) -> None:
    response = clients.HostConfig.bulk_create(
        entries=[
            {
                "host_name": "ding",
                "folder": "/",
                "attributes": {"ipaddress": "127.0.0.2"},
            },
            {
                "host_name": "dong",
                "folder": "/",
                "attributes": {"ipaddress": "127.0.0.2", "site": "NO_SITE"},
            },
        ]
    ).assert_status_code(HTTPStatus.OK)
    assert len(response.json["value"]) == 2

    clients.HostConfig.bulk_edit(
        entries=[
            {
                "host_name": "ding",
                "update_attributes": {
                    "locked_by": {
                        "site_id": "site_id",
                        "program_id": "dcd",
                        "instance_id": "connection_id",
                    },
                    "locked_attributes": ["alias"],
                },
            },
        ]
    ).assert_status_code(HTTPStatus.OK)

    # verify attribute ipaddress is set corretly
    response = clients.HostConfig.get(host_name="ding")

    api_attributes = response.json["extensions"]["attributes"]
    assert api_attributes["locked_by"] == {
        "instance_id": "connection_id",
        "program_id": "dcd",
        "site_id": "site_id",
    }
    assert api_attributes["locked_attributes"] == ["alias"]


@pytest.mark.parametrize(
    "bake_agent,called",
    [
        (True, True),
        (False, False),
        (None, False),
    ],
)
def test_openapi_add_cluster_bake_agent_parameter(
    bake_agent: bool,
    called: bool,
    suppress_bake_agents_in_background: MagicMock,
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="foobar", bake_agent=bake_agent).assert_status_code(
        HTTPStatus.OK
    )

    if called:
        suppress_bake_agents_in_background.assert_called_once_with(["foobar"], debug=False)
    else:
        suppress_bake_agents_in_background.assert_not_called()
    suppress_bake_agents_in_background.reset_mock()

    clients.HostConfig.create_cluster(
        host_name="bazfoo", nodes=["foobar"], bake_agent=bake_agent
    ).assert_status_code(HTTPStatus.OK)

    if called:
        suppress_bake_agents_in_background.assert_called_once_with(["bazfoo"], debug=False)
    else:
        suppress_bake_agents_in_background.assert_not_called()


@pytest.mark.parametrize(
    "bake_agent,called",
    [
        ("1", True),
        ("0", False),
        (None, False),
    ],
)
def test_openapi_bulk_add_hosts_bake_agent_parameter(
    clients: ClientRegistry,
    bake_agent: Literal["0", "1"] | None,
    called: bool,
    suppress_bake_agents_in_background: MagicMock,
) -> None:
    resp = clients.HostConfig.bulk_create(
        entries=[
            {
                "host_name": "foobar",
                "folder": "/",
                "attributes": {"ipaddress": "127.0.0.2"},
            },
            {
                "host_name": "sample",
                "folder": "/",
                "attributes": {
                    "ipaddress": "127.0.0.2",
                    "site": "NO_SITE",
                },
            },
        ],
        bake_agent=bake_agent,
    )

    assert len(resp.json["value"]) == 2

    if called:
        suppress_bake_agents_in_background.assert_called_once_with(
            ["foobar", "sample"], debug=False
        )
    else:
        suppress_bake_agents_in_background.assert_not_called()


def test_openapi_hosts(
    monkeypatch: pytest.MonkeyPatch,
    clients: ClientRegistry,
) -> None:
    resp = clients.HostConfig.create(host_name="foobar").assert_status_code(HTTPStatus.OK)

    assert isinstance(resp.json["extensions"]["attributes"]["meta_data"]["created_at"], str)
    assert isinstance(resp.json["extensions"]["attributes"]["meta_data"]["updated_at"], str)

    resp = clients.HostConfig.follow_link(resp.json, "self")
    resp.assert_status_code(HTTPStatus.OK)

    attributes = {
        "ipaddress": "127.0.0.1",
        "snmp_community": {
            "type": "v1_v2_community",
            "community": "blah",
        },
    }
    resp = clients.HostConfig.follow_link(
        resp.json,
        ".../update",
        extra_params={"attributes": attributes},
        headers={"If-Match": resp.headers["ETag"]},
    )

    got_attributes = resp.json["extensions"]["attributes"]
    assert got_attributes["ipaddress"] == "127.0.0.1"
    # SNMP community is redacted on GET responses: the type round-trips but the
    # secret value must never appear in the response body.
    assert got_attributes["snmp_community"] == {"type": "v1_v2_community"}
    assert "community" not in got_attributes["snmp_community"]

    resp = clients.HostConfig.follow_link(
        resp.json,
        ".../update",
        extra_params={"update_attributes": {"alias": "bar"}},
        headers={"If-Match": resp.headers["ETag"], "Accept": "application/json"},
    )
    resp.assert_status_code(HTTPStatus.OK)
    assert resp.json["extensions"]["attributes"]["alias"] == "bar"

    resp = clients.HostConfig.follow_link(
        resp.json,
        ".../update",
        extra_params={"remove_attributes": ["alias"]},
        headers={"If-Match": resp.headers["ETag"]},
    )

    assert list(resp.json["extensions"]["attributes"].items()) >= list(
        {"ipaddress": "127.0.0.1"}.items()
    )
    assert "alias" not in resp.json["extensions"]["attributes"]

    # make sure changes are written to disk:
    clients.HostConfig.follow_link(resp.json, "self").assert_status_code(HTTPStatus.OK)
    assert list(resp.json["extensions"]["attributes"].items()) >= list(
        {"ipaddress": "127.0.0.1"}.items()
    )

    # also try to update with wrong attribute
    clients.HostConfig.follow_link(
        resp.json,
        ".../update",
        extra_params={"attributes": {"foobaz": "bar"}},
        headers={"If-Match": resp.headers["ETag"]},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.delete_host.delete_hosts",
        lambda *args, **kwargs: DeleteHostsResult(),  # noqa: ARG005
    )
    clients.HostConfig.follow_link(resp.json, ".../delete").assert_status_code(
        HTTPStatus.NO_CONTENT
    )


def test_openapi_host_update_after_move(
    clients: ClientRegistry,
) -> None:
    clients.ContactGroup.create(
        name="all",
        alias="all_alias",
    )
    clients.Folder.create(
        folder_name="source_folder",
        title="source_folder",
        parent="/",
        attributes={"contactgroups": {"groups": ["all"]}},
    )
    clients.Folder.create(
        folder_name="target_folder",
        title="target_folder",
        parent="/",
        attributes={"contactgroups": {"groups": ["all"]}},
    )
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/source_folder",
    )
    clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/target_folder",
    )
    clients.HostConfig.edit(
        host_name="TestHost1",
        attributes={"alias": "foo"},
    )


def test_move_host(clients: ClientRegistry) -> None:
    clients.Folder.create(
        folder_name="Folder1",
        title="folder1",
        parent="/",
    )
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/",
    )
    clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/Folder1",
    )


def test_openapi_bulk_hosts(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.bulk_delete_host.delete_hosts",
        lambda *args, **kwargs: DeleteHostsResult(),  # noqa: ARG005
    )

    resp = clients.HostConfig.bulk_create(
        entries=[
            {
                "host_name": "foobar",
                "folder": "/",
                "attributes": {"ipaddress": "127.0.0.2"},
            },
            {
                "host_name": "sample",
                "folder": "/",
                "attributes": {
                    "ipaddress": "127.0.0.2",
                    "site": "NO_SITE",
                },
            },
        ]
    )
    assert len(resp.json["value"]) == 2

    clients.HostConfig.bulk_edit(
        entries=[
            {
                "host_name": "foobar",
                "attributes": {
                    "ipaddress": "192.168.1.1",
                    "tag_address_family": "ip-v4-only",
                },
            }
        ]
    )

    # verify attribute ipaddress is set correctly
    resp2 = clients.HostConfig.get(host_name="foobar")
    assert resp2.json["extensions"]["attributes"]["ipaddress"] == "192.168.1.1"

    # remove attribute ipaddress via bulk request
    clients.HostConfig.bulk_edit(
        entries=[{"host_name": "foobar", "remove_attributes": ["ipaddress"]}],
    )

    # verify attribute ipaddress was removed correctly
    resp3 = clients.HostConfig.get(host_name="foobar")
    assert "ipaddress" not in resp3.json["extensions"]["attributes"]

    # adding invalid attribute should fail
    clients.HostConfig.bulk_edit(
        entries=[{"host_name": "foobar", "attributes": {"foobaz": "bar"}}],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    # delete host with bulk delete
    clients.HostConfig.bulk_delete(entries=["foobar", "sample"])


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_bulk_simple(clients: ClientRegistry) -> None:
    clients.HostConfig.bulk_create(
        entries=[{"host_name": "example.com", "folder": "/", "attributes": {}}],
    )


@pytest.mark.usefixtures("suppress_remote_automation_calls", "base", "aut_user_auth_wsgi_app")
def test_openapi_bulk_with_failed(clients: ClientRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(
        _self: Folder,
        _host_name: HostName,
        _attributes: HostAttributes,
        *,
        acting_user: LoggedInUser,
    ) -> HostAttributes:
        if _host_name == "foobar":
            raise MKUserError(None, "fail")
        return _attributes

    monkeypatch.setattr(
        "cmk.gui.watolib.hosts_and_folders.Folder.verify_and_update_host_details",
        _raise,
    )

    resp = clients.HostConfig.bulk_create(
        entries=[
            {"host_name": "foobar", "folder": "/", "attributes": {}},
            {"host_name": "example.com", "folder": "/", "attributes": {}},
        ],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    assert resp.json["ext"]["failed_hosts"] == {"foobar": "Validation failed: fail"}
    assert [e["id"] for e in resp.json["ext"]["succeeded_hosts"]["value"]] == ["example.com"]


@pytest.fixture(name="custom_host_attribute")
def _custom_host_attribute() -> Iterator[None]:
    attr = CustomHostAttrSpec(
        {
            "name": "foo",
            "title": "bar",
            "help": "foo",
            "topic": "basic",
            "type": "TextAscii",
            "add_custom_macro": False,
            "show_in_table": False,
        }
    )
    with custom_host_attribute_ctx({"user": [], "host": [attr]}):
        yield


@pytest.fixture(name="custom_host_attribute_basic_topic")
def _custom_host_attribute_with_basic_topic() -> Iterator[None]:
    attr = CustomHostAttrSpec(
        {
            "name": "foo",
            "title": "bar",
            "help": "foo",
            "topic": "basic",
            "type": "TextAscii",
            "add_custom_macro": False,
            "show_in_table": False,
        }
    )
    with custom_host_attribute_ctx({"user": [], "host": [attr]}):
        yield


@contextlib.contextmanager
def custom_host_attribute_ctx(attrs: CustomAttrSpecs) -> Iterator[None]:
    try:
        save_custom_attrs_to_mk_file(attrs)
        yield
    finally:
        save_custom_attrs_to_mk_file({"user": [], "host": []})


def test_openapi_host_created_timestamp(clients: ClientRegistry) -> None:
    HOSTNAME = "foobar.com"

    # Create host
    response = clients.HostConfig.create(
        host_name=HOSTNAME, folder="/", attributes={"ipaddress": "192.168.0.123"}
    )
    created_at_create = response.json["extensions"]["attributes"]["meta_data"]["created_at"]

    # Get host
    response = clients.HostConfig.get(host_name=HOSTNAME)
    created_at_get = response.json["extensions"]["attributes"]["meta_data"]["created_at"]

    # Update host
    response = clients.HostConfig.edit(
        host_name=HOSTNAME, attributes={"ipaddress": "192.168.0.124"}
    )
    created_at_update = response.json["extensions"]["attributes"]["meta_data"]["created_at"]

    assert created_at_create == created_at_get == created_at_update


@pytest.mark.usefixtures("custom_host_attribute")
@pytest.mark.usefixtures("with_host")
def test_openapi_host_has_deleted_custom_attributes(clients: ClientRegistry) -> None:
    # Known custom attribute
    clients.HostConfig.get(host_name="example.com")

    # Set the attribute on the host
    clients.HostConfig.edit(host_name="example.com", attributes={"foo": "bar"})

    # Try to get it with the attribute already deleted
    with custom_host_attribute_ctx({"user": [], "host": []}):
        resp = clients.HostConfig.get(host_name="example.com")

        # foo will still show up in the response, even though it is deleted.
        assert "foo" in resp.json["extensions"]["attributes"]


@pytest.mark.usefixtures("custom_host_attribute")
@pytest.mark.usefixtures("with_host")
def test_openapi_host_custom_attributes(clients: ClientRegistry) -> None:
    # Known custom attribute
    clients.HostConfig.get(
        host_name="example.com",
    )

    clients.HostConfig.edit(
        host_name="example.com",
        attributes={"foo": "bar"},
    )

    # Internal, non-editable attributes shall not be settable.
    clients.HostConfig.edit(
        host_name="example.com",
        attributes={"meta_data": "bar"},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    # Unknown custom attribute
    clients.HostConfig.get(
        host_name="example.com",
    )

    clients.HostConfig.edit(
        host_name="example.com",
        attributes={"foo2": "bar"},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("with_host")
def test_openapi_host_collection(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.get_all()

    for host in resp.json["value"]:
        # Check that all entries are domain objects
        assert "extensions" in host
        assert "members" in host
        assert "title" in host
        assert "id" in host


@pytest.mark.usefixtures("with_host")
def test_openapi_host_collection_effective_attributes(clients: ClientRegistry) -> None:
    resp1 = clients.HostConfig.get_all(effective_attributes=True)
    for host in resp1.json["value"]:
        assert isinstance(host["extensions"]["effective_attributes"], dict)

    resp2 = clients.HostConfig.get_all(effective_attributes=False)
    for host in resp2.json["value"]:
        assert "effective_attributes" not in host["extensions"]


@pytest.mark.usefixtures("with_host")
def test_host_collection_fields(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.get_all(fields="(id)")
    assert resp.json == {"id": "host"}, "Expected only the id field to be returned"

    resp = clients.HostConfig.get_all(fields="!(value~extensions)")
    assert "value" in resp.json, "Expected the value field to be returned"
    for host in resp.json["value"]:
        assert host.get("links"), "Expected the links field to be returned and computed"
        assert "extensions" not in host, "Expected the extensions field to not be returned"


def test_host_collection_invalid_fields(clients: ClientRegistry) -> None:
    clients.HostConfig.get_all(fields="invalid_filter", expect_ok=False).assert_status_code(
        HTTPStatus.BAD_REQUEST
    )


@pytest.mark.usefixtures("with_host")
def test_openapi_list_hosts_include_links(clients: ClientRegistry) -> None:
    default_response = clients.HostConfig.get_all()
    enabled_response = clients.HostConfig.get_all(include_links=True)
    disabled_response = clients.HostConfig.get_all(include_links=False)

    assert len(default_response.json["value"]) > 0

    assert default_response.json == disabled_response.json
    assert any(bool(value["links"]) for value in enabled_response.json["value"])
    assert all("links" not in value for value in disabled_response.json["value"])


@pytest.mark.usefixtures("inline_background_jobs")
def test_openapi_host_rename(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.rename_host._has_pending_changes",
        lambda x: False,  # noqa: ARG005
    )
    automation = mocker.patch("cmk.gui.watolib.host_rename.rename_hosts")

    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
    )
    clients.HostConfig.rename(
        host_name="foobar",
        new_name="foobaz",
    ).assert_status_code(HTTPStatus.NO_CONTENT)
    automation.assert_called_once()


def test_openapi_host_rename_ignores_if_match_etag(clients: ClientRegistry) -> None:
    """Host rename does not enforce the ETag precondition: an arbitrary/stale ``If-Match`` is
    ignored rather than rejected with 412/428. Pinned to v1 to assert this against the versioned
    endpoint explicitly.

    Creating the host leaves pending changes, so the rename is refused with 409 - which still
    proves the ETag was not the reason for rejection (a verified precondition would yield 412)."""
    clients.HostConfig.create(host_name="foobar", folder="/")
    resp = clients.HostConfig.request(
        "put",
        url="/objects/host_config/foobar/actions/rename/invoke",
        body={"new_name": "foobaz"},
        api_version=APIVersion.V1,
        headers={"If-Match": '"stale-bogus-etag"'},
        expect_ok=False,
        follow_redirects=False,
    )
    resp.assert_status_code(HTTPStatus.CONFLICT)


def test_openapi_host_rename_wait_for_completion_without_job(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.rename_wait_for_completion(
        expect_ok=False, follow_redirects=False
    ).assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_rename_error_on_not_existing_host(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.rename_host._has_pending_changes",
        lambda x: False,  # noqa: ARG005
    )

    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
    )
    clients.HostConfig.get("foobar")
    clients.HostConfig.rename(
        host_name="fooba",
        new_name="foobaz",
        follow_redirects=False,
        expect_ok=False,
    )


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_rename_on_invalid_hostname(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.rename_host._has_pending_changes",
        lambda x: False,  # noqa: ARG005
    )

    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
    )
    clients.HostConfig.get("foobar")
    clients.HostConfig.rename(
        host_name="foobar",
        new_name="foobar",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_rename_locked_by_quick_setup(
    clients: ClientRegistry,
    quick_setup_config_bundle: tuple[BundleId, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "cmk.gui.openapi.api_endpoints.host_config.rename_host._has_pending_changes",
        lambda x: False,  # noqa: ARG005
    )

    bundle_id, program_id = quick_setup_config_bundle
    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
        attributes={
            "locked_by": {
                "site_id": "heute",
                "program_id": program_id,
                "instance_id": bundle_id,
            }
        },
    )
    clients.HostConfig.rename(
        host_name="foobar",
        new_name="foobar123",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("suppress_remote_automation_calls", "monkeypatch")
def test_openapi_host_delete_locked_by_quick_setup(
    clients: ClientRegistry, quick_setup_config_bundle: tuple[BundleId, str]
) -> None:
    bundle_id, program_id = quick_setup_config_bundle
    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
        attributes={
            "locked_by": {
                "site_id": "heute",
                "program_id": program_id,
                "instance_id": bundle_id,
            }
        },
    )
    clients.HostConfig.delete(
        host_name="foobar",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("suppress_remote_automation_calls", "monkeypatch")
def test_openapi_host_update_locked_by_quick_setup(
    clients: ClientRegistry, quick_setup_config_bundle: tuple[BundleId, str]
) -> None:
    bundle_id, program_id = quick_setup_config_bundle
    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
        attributes={
            "tag_address_family": "no-ip",
            "locked_attributes": ["tag_address_family"],
            "locked_by": {
                "site_id": "heute",
                "program_id": program_id,
                "instance_id": bundle_id,
            },
        },
    )
    clients.HostConfig.edit(
        host_name="foobar",
        attributes={"tag_address_family": "no-ip"},  # should fail because we remove the lock
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    clients.HostConfig.edit(
        host_name="foobar",
        update_attributes={"tag_address_family": "ip-v4-only"},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    clients.HostConfig.edit(
        host_name="foobar",
        remove_attributes=["tag_address_family"],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_folder_config_normalization(clients: ClientRegistry) -> None:
    def _create_folder(fname: str, parent: str) -> None:
        clients.Folder.create(folder_name=fname, title=fname, parent=parent)
        parent += f"{fname}~"

    def _create_folders_recursive(folders: Sequence[str]) -> None:
        _create_folder(folders[0], "~")
        parent = f"~{folders[0]}"
        for fname in folders[1:]:
            _create_folder(fname, parent)
            parent += f"~{fname}"

    _create_folders_recursive(["I", "want", "those"])

    clients.HostConfig.create(host_name="foobar", folder="/I/want/those")
    resp = clients.HostConfig.get(host_name="foobar")
    assert resp.json["extensions"]["folder"] == "/I/want/those"


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_rename_with_pending_activate_changes(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(
        host_name="foobar",
        folder="/",
    )
    clients.HostConfig.get(
        host_name="foobar",
    )
    clients.HostConfig.rename(
        host_name="foobar",
        new_name="foobaz",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.CONFLICT)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_move(clients: ClientRegistry) -> None:
    clients.ContactGroup.create(
        name="all",
        alias="all_alias",
    )
    clients.Folder.create(
        folder_name="source_folder",
        title="source_folder",
        parent="/",
        attributes={"contactgroups": {"groups": ["all"]}},
    )
    clients.Folder.create(
        folder_name="target_folder",
        title="target_folder",
        parent="/",
        attributes={"contactgroups": {"groups": ["all"]}},
    )
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/source_folder",
    )
    clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/target_folder",
    )


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_move_to_non_valid_folder(clients: ClientRegistry) -> None:
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/",
    )
    clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/folder-that-does-not-exist",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_move_of_non_existing_host(clients: ClientRegistry) -> None:
    clients.HostConfig.move(
        host_name="foobaz",
        target_folder="/",
        expect_ok=False,
    ).assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("suppress_remote_automation_calls")
def test_openapi_host_update_invalid(clients: ClientRegistry) -> None:
    clients.HostConfig.create(
        host_name="example.com",
        folder="/",
    )
    clients.HostConfig.edit(
        host_name="example.com",
        attributes={"ipaddress": "192.168.0.123"},
        update_attributes={"ipaddress": "192.168.0.123"},
        remove_attributes=["tag_foobar"],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_create_host_with_contact_group(clients: ClientRegistry) -> None:
    clients.ContactGroup.create(
        name="code_monkeys",
        alias="banana_team",
    )
    clients.HostConfig.create(
        host_name="example.com",
        folder="/",
        attributes={
            "ipaddress": "192.168.0.123",
            "contactgroups": {
                "groups": ["code_monkeys"],
                "use": False,
                "use_for_services": False,
                "recurse_use": False,
                "recurse_perms": False,
            },
        },
    )


@pytest.mark.usefixtures("custom_host_attribute_basic_topic")
def test_openapi_host_with_custom_attributes(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.create(
        host_name="example.com",
        attributes={
            "ipaddress": "192.168.0.123",
            "foo": "abc",
        },
    )
    assert "ipaddress" in resp.json["extensions"]["attributes"]
    assert "foo" in resp.json["extensions"]["attributes"]

    # remove custom attribute
    resp = clients.HostConfig.edit(
        host_name="example.com",
        remove_attributes=["foo"],
    )
    assert "foo" not in resp.json["extensions"]["attributes"]


def test_openapi_host_with_inventory_failed(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.create(
        host_name="example.com",
        folder="/",
        attributes={
            "ipaddress": "192.168.0.123",
            "inventory_failed": True,
        },
    )
    assert resp.json["extensions"]["attributes"]["inventory_failed"] is True


def test_openapi_host_with_waiting_for_discovery(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.create(
        host_name="example.com",
        folder="/",
        attributes={
            "ipaddress": "192.168.0.123",
            "waiting_for_discovery": True,
        },
    )
    assert resp.json["extensions"]["attributes"]["waiting_for_discovery"] is True


def test_openapi_host_with_invalid_labels(clients: ClientRegistry) -> None:
    clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"labels": {"label": ["invalid_label_entry", "another_one"]}},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"labels": {"la:bel": "value"}},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_host_with_multi_colon_label_value(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"labels": {"net": "ip:v4"}},
    )
    assert resp.json["extensions"]["attributes"]["labels"] == {"net": "ip:v4"}


def test_openapi_host_non_existent_site(clients: ClientRegistry) -> None:
    non_existing_site_name = "i_am_not_existing"
    resp = clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"site": non_existing_site_name},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    errors = _field_errors(resp.json["fields"], "site")
    assert [e["type"] for e in errors] == ["value_error"]
    assert non_existing_site_name in errors[0]["msg"]


def test_openapi_host_with_labels(clients: ClientRegistry) -> None:
    resp = clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"labels": {"label": "value"}},
    )
    assert resp.json["extensions"]["attributes"]["labels"] == {"label": "value"}


def test_openapi_host_with_invalid_snmp_community_option(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes={"snmp_community": {"type": "v1_v2_community"}},
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_all_hosts_with_non_existing_site(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mock_all_hosts_recursively(_cls: Folder) -> dict[HostName, Host]:
        return {
            HostName("foo"): Host(
                folder=_tree_from_disk().root_folder(),
                host_name=HostName("foo"),
                attributes=HostAttributes({"site": SiteId("a_non_existing_site")}),
                cluster_nodes=None,
            )
        }

    monkeypatch.setattr(Folder, "all_hosts_recursively", mock_all_hosts_recursively)
    clients.HostConfig.get_all()


def test_openapi_host_with_non_existing_site(
    clients: ClientRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mock_host(self: FolderTree, _hostname: HostName) -> Host:
        return Host(
            folder=_tree_from_disk().root_folder(),
            host_name=HostName("foo"),
            attributes=HostAttributes({"site": SiteId("a_non_existing_site")}),
            cluster_nodes=None,
        )

    monkeypatch.setattr(FolderTree, "host", mock_host)
    resp = clients.HostConfig.get(host_name="foo")
    assert resp.json["extensions"]["attributes"]["site"] == "Unknown Site: a_non_existing_site"


def test_openapi_bulk_create_permission_missmatch_regression(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.bulk_create(entries=[])


def test_openapi_host_config_attributes_as_string_crash_regression(
    clients: ClientRegistry,
) -> None:
    attributes = "{'ipaddress':'192.168.0.123'}"  # note that this is a str
    resp = clients.HostConfig.create(
        folder="/",
        host_name="example.com",
        attributes=attributes,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)

    errors = _field_errors(resp.json["fields"], "attributes")
    assert any(e["type"] == "value_error" for e in errors), errors


@pytest.mark.usefixtures("with_host")
def test_openapi_host_config_effective_attributes_schema_regression(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostConfig.get("heute", effective_attributes=True)
    assert isinstance(
        resp.json["extensions"]["effective_attributes"]["meta_data"]["created_at"], str
    )
    assert isinstance(
        resp.json["extensions"]["effective_attributes"]["meta_data"]["updated_at"], str
    )


def test_openapi_host_config_ipmi_credentials_empty(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "management_ipmi_credentials": None,
            "management_snmp_community": None,
        },
    ).assert_status_code(HTTPStatus.OK)
    resp = clients.HostConfig.get("heute")
    resp.assert_status_code(HTTPStatus.OK)
    assert resp.json["extensions"]["attributes"]["management_ipmi_credentials"] is None
    assert resp.json["extensions"]["attributes"]["management_snmp_community"] is None


def test_openapi_host_config_snmp_v1_v2_community_redacted_on_get(
    clients: ClientRegistry,
) -> None:
    """The stored SNMP v1/v2 community must never be returned on GET responses."""
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "snmp_community": {"type": "v1_v2_community", "community": "super-secret"},
        },
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.get("heute").assert_status_code(HTTPStatus.OK)
    snmp = resp.json["extensions"]["attributes"]["snmp_community"]
    assert snmp == {"type": "v1_v2_community"}
    assert "community" not in snmp


def test_openapi_host_config_snmpv3_auth_no_priv_password_redacted_on_get(
    clients: ClientRegistry,
) -> None:
    """The stored SNMPv3 authNoPriv pass phrase must never be returned on GET responses."""
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "snmp_community": {
                "type": "v3_auth_no_privacy",
                "auth_protocol": "SHA-2-256",
                "security_name": "alice",
                "auth_password": "auth-secret-1",
            },
        },
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.get("heute").assert_status_code(HTTPStatus.OK)
    snmp = resp.json["extensions"]["attributes"]["snmp_community"]
    assert snmp == {
        "type": "v3_auth_no_privacy",
        "auth_protocol": "SHA-2-256",
        "security_name": "alice",
    }
    assert "auth_password" not in snmp


def test_openapi_host_config_snmpv3_auth_priv_passwords_redacted_on_get(
    clients: ClientRegistry,
) -> None:
    """Both SNMPv3 authPriv pass phrases must never be returned on GET responses."""
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "snmp_community": {
                "type": "v3_auth_privacy",
                "auth_protocol": "SHA-2-256",
                "security_name": "bob",
                "auth_password": "auth-secret-1",
                "privacy_protocol": "AES-128",
                "privacy_password": "priv-secret-1",
            },
        },
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.get("heute").assert_status_code(HTTPStatus.OK)
    snmp = resp.json["extensions"]["attributes"]["snmp_community"]
    assert snmp == {
        "type": "v3_auth_privacy",
        "auth_protocol": "SHA-2-256",
        "security_name": "bob",
        "privacy_protocol": "AES-128",
    }
    assert "auth_password" not in snmp
    assert "privacy_password" not in snmp


def test_openapi_host_config_ipmi_password_redacted_on_get(
    clients: ClientRegistry,
) -> None:
    """The stored IPMI password must never be returned on GET responses."""
    _create_host_with_management_board(
        HostAttributes(
            {
                "management_protocol": "ipmi",
                "management_address": HostAddress("127.0.0.1"),
                "management_ipmi_credentials": {
                    "username": "ipmi-user",
                    "password": "ipmi-secret",
                },
            }
        )
    )

    resp = clients.HostConfig.get("heute").assert_status_code(HTTPStatus.OK)
    ipmi = resp.json["extensions"]["attributes"]["management_ipmi_credentials"]
    assert ipmi == {"username": "ipmi-user"}
    assert "password" not in ipmi


def test_openapi_host_config_management_snmp_community_redacted_on_get(
    clients: ClientRegistry,
) -> None:
    """Management-board SNMP credentials must redact secrets on GET responses."""
    _create_host_with_management_board(
        HostAttributes(
            {
                "management_protocol": "snmp",
                "management_address": HostAddress("127.0.0.1"),
                "management_snmp_community": "mgmt-secret",
            }
        )
    )

    resp = clients.HostConfig.get("heute").assert_status_code(HTTPStatus.OK)
    snmp = resp.json["extensions"]["attributes"]["management_snmp_community"]
    assert snmp == {"type": "v1_v2_community"}
    assert "community" not in snmp


@pytest.mark.parametrize(
    "etag, status",
    [
        pytest.param(None, HTTPStatus.PRECONDITION_REQUIRED, id="no If-Match"),
        pytest.param("invalid_etag", HTTPStatus.PRECONDITION_FAILED, id="wrong If-Match"),
    ],
)
def test_openapi_host_config_snmp_community_not_returned_on_etag_error(
    clients: ClientRegistry, etag: IF_MATCH_HEADER_OPTIONS, status: HTTPStatus
) -> None:
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "snmp_community": {"type": "v1_v2_community", "community": "super-secret"},
        },
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.edit(
        "heute", update_attributes={"alias": "heute"}, etag=etag, expect_ok=False
    )

    resp.assert_status_code(status)
    assert b"super-secret" not in (resp.body or b"")


def test_openapi_host_config_redacted_snmp_credentials_roundtrip_no_500(
    clients: ClientRegistry,
) -> None:
    """GET then PUT of redacted SNMPv3 authPriv credentials must not 500.

    The `to_internal` methods in cmk/gui/openapi/api_endpoints/models/attributes.py
    assert that the secret fields are not `ApiOmitted` (e.g. line 137). After
    redaction those fields *are* ApiOmitted, so a plain GET-then-PUT fires the
    asserts and currently returns a 500; the converters should raise
    `ProblemException` (-> 400) instead.
    """
    clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={
            "snmp_community": {
                "type": "v3_auth_privacy",
                "auth_protocol": "SHA-2-256",
                "security_name": "bob",
                "auth_password": "auth-secret-1",
                "privacy_protocol": "AES-128",
                "privacy_password": "priv-secret-1",
            },
        },
        api_version=APIVersion.UNSTABLE,
    ).assert_status_code(HTTPStatus.OK)

    get_resp = clients.HostConfig.request(
        "get",
        url="/objects/host_config/heute",
        api_version=APIVersion.UNSTABLE,
    )
    get_resp.assert_status_code(HTTPStatus.OK)
    redacted_snmp = get_resp.json["extensions"]["attributes"]["snmp_community"]

    edit_resp = clients.HostConfig.request(
        "put",
        url="/objects/host_config/heute",
        body={"update_attributes": {"snmp_community": redacted_snmp}},
        headers={"If-Match": "*", "Accept": "application/json"},
        api_version=APIVersion.UNSTABLE,
        expect_ok=False,
    )
    assert edit_resp.status_code != HTTPStatus.INTERNAL_SERVER_ERROR, (
        f"Round-tripping redacted snmp_community returned 500: {edit_resp.json}"
    )


@pytest.mark.usefixtures("with_host")
def test_openapi_host_config_show_host_disregards_contact_groups(
    clients: ClientRegistry,
) -> None:
    """This test makes sure a user cannot see the config of a host that is not assigned to their contact groups."""
    clients.ContactGroup.create("no_hosts_in_here", alias="no_hosts_in_here")
    clients.ContactGroup.create("all_hosts_in_here", alias="all_hosts_in_here")

    clients.User.create(
        username="unable_to_see_host",
        fullname="unable_to_see_host",
        customer=None,
        contactgroups=["no_hosts_in_here"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )

    clients.Rule.create(
        "host_contactgroups",
        value_raw="'all_hosts_in_here'",
        folder="/",
        conditions={},
    )

    clients.Host.set_credentials("unable_to_see_host", "supersecretish")

    clients.HostConfig.get("heute", expect_ok=False).assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_show_host_accessible_to_folder_contact(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """A user who is a member of the folder's contact group can fetch the host config
    even without the 'wato.see_all_folders' permission (which is only held by admins)."""
    clients.ContactGroup.create("folder_cg", alias="folder_cg")
    clients.User.create(
        username="folder_member",
        fullname="folder_member",
        customer=None,
        contactgroups=["folder_cg"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.Folder.create(
        title="restricted_folder",
        parent="/",
        folder_name="restricted_folder",
        attributes={"contactgroups": {"groups": ["folder_cg"], "recurse_perms": True}},
    )
    clients.HostConfig.create(host_name="restricted_host", folder="/restricted_folder")

    clients.HostConfig.set_credentials("folder_member", "supersecretish")

    resp = clients.HostConfig.request(
        "get",
        url="/objects/host_config/restricted_host",
        api_version=api_version,
    )
    resp.assert_status_code(HTTPStatus.OK)
    assert resp.json["id"] == "restricted_host"


@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_show_host_inaccessible_to_non_folder_contact(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """A user who is NOT a member of the folder's contact group gets 404, indistinguishable
    from a host that does not exist, so that host existence is not leaked."""
    clients.ContactGroup.create("correct_cg", alias="correct_cg")
    clients.ContactGroup.create("wrong_cg", alias="wrong_cg")
    clients.User.create(
        username="wrong_member",
        fullname="wrong_member",
        customer=None,
        contactgroups=["wrong_cg"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.Folder.create(
        title="restricted_folder",
        parent="/",
        folder_name="restricted_folder",
        attributes={"contactgroups": {"groups": ["correct_cg"], "recurse_perms": True}},
    )
    clients.HostConfig.create(host_name="restricted_host", folder="/restricted_folder")

    clients.HostConfig.set_credentials("wrong_member", "supersecretish")

    resp = clients.HostConfig.request(
        "get",
        url="/objects/host_config/restricted_host",
        api_version=api_version,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("with_host")
@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_show_host_requires_permission_cmk_25482(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """Regression test for CMK-25482: show_host must not be accessible to users without
    any host-read permission (no wato.see_all_folders, no contact group membership)."""
    clients.User.create(
        username="no_permission_user",
        fullname="no_permission_user",
        customer=None,
        roles=["guest"],
        contactgroups=[],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )

    clients.HostConfig.set_credentials("no_permission_user", "supersecretish")

    resp = clients.HostConfig.request(
        "get",
        url="/objects/host_config/heute",
        api_version=api_version,
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_update_host_accessible_to_folder_contact(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """A user who is a member of the folder's contact group can update a host's config
    even without the 'wato.see_all_folders' permission (which is only held by admins)."""
    clients.ContactGroup.create("folder_cg", alias="folder_cg")
    clients.User.create(
        username="folder_member",
        fullname="folder_member",
        customer=None,
        roles=["user"],
        contactgroups=["folder_cg"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.Folder.create(
        title="restricted_folder",
        parent="/",
        folder_name="restricted_folder",
        attributes={"contactgroups": {"groups": ["folder_cg"], "recurse_perms": True}},
    )
    clients.HostConfig.create(host_name="restricted_host", folder="/restricted_folder")

    clients.HostConfig.set_credentials("folder_member", "supersecretish")

    resp = clients.HostConfig.request(
        "put",
        url="/objects/host_config/restricted_host",
        body={"update_attributes": {"alias": "renamed"}},
        api_version=api_version,
        headers={"If-Match": "*"},
    )
    resp.assert_status_code(HTTPStatus.OK)


@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_update_host_inaccessible_to_non_folder_contact(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """A user who is NOT a member of the folder's contact group gets 404, indistinguishable
    from a host that does not exist, so that host existence is not leaked."""
    clients.ContactGroup.create("correct_cg", alias="correct_cg")
    clients.ContactGroup.create("wrong_cg", alias="wrong_cg")
    clients.User.create(
        username="wrong_member",
        fullname="wrong_member",
        customer=None,
        contactgroups=["wrong_cg"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.Folder.create(
        title="restricted_folder",
        parent="/",
        folder_name="restricted_folder",
        attributes={"contactgroups": {"groups": ["correct_cg"], "recurse_perms": True}},
    )
    clients.HostConfig.create(host_name="restricted_host", folder="/restricted_folder")

    clients.HostConfig.set_credentials("wrong_member", "supersecretish")

    resp = clients.HostConfig.request(
        "put",
        url="/objects/host_config/restricted_host",
        body={"update_attributes": {"alias": "renamed"}},
        api_version=api_version,
        headers={"If-Match": "*"},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


def test_update_host_v1_unifies_404_for_missing_and_forbidden(
    clients: ClientRegistry,
) -> None:
    """The V1 update_host endpoint must return identical 404 responses for a non-existent
    host and an existing host the user has no read access to, so existence is not leaked."""
    clients.ContactGroup.create("correct_cg", alias="correct_cg")
    clients.ContactGroup.create("wrong_cg", alias="wrong_cg")
    clients.User.create(
        username="wrong_member",
        fullname="wrong_member",
        customer=None,
        contactgroups=["wrong_cg"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )
    clients.Folder.create(
        title="restricted_folder",
        parent="/",
        folder_name="restricted_folder",
        attributes={"contactgroups": {"groups": ["correct_cg"], "recurse_perms": True}},
    )
    clients.HostConfig.create(host_name="restricted_host", folder="/restricted_folder")

    clients.HostConfig.set_credentials("wrong_member", "supersecretish")

    resp_existing = clients.HostConfig.request(
        "put",
        url="/objects/host_config/restricted_host",
        body={"update_attributes": {"alias": "renamed"}},
        api_version=APIVersion.V1,
        headers={"If-Match": "*"},
        expect_ok=False,
    )
    resp_missing = clients.HostConfig.request(
        "put",
        url="/objects/host_config/nonexistent_host",
        body={"update_attributes": {"alias": "renamed"}},
        api_version=APIVersion.V1,
        headers={"If-Match": "*"},
        expect_ok=False,
    )
    resp_existing.assert_status_code(HTTPStatus.NOT_FOUND)
    resp_missing.assert_status_code(HTTPStatus.NOT_FOUND)
    assert resp_existing.json["detail"] == resp_missing.json["detail"]
    assert resp_existing.json["title"] == resp_missing.json["title"]


@pytest.mark.usefixtures("with_host")
@pytest.mark.parametrize("api_version", [APIVersion.V1, APIVersion.UNSTABLE])
def test_update_host_denied_for_user_without_permissions(
    clients: ClientRegistry,
    api_version: APIVersion,
) -> None:
    """Regression test: update_host must not be accessible to users without any host-write
    permission (no wato.see_all_folders, no contact group membership)."""
    clients.User.create(
        username="no_permission_user",
        fullname="no_permission_user",
        customer=None,
        roles=["guest"],
        contactgroups=[],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )

    clients.HostConfig.set_credentials("no_permission_user", "supersecretish")

    resp = clients.HostConfig.request(
        "put",
        url="/objects/host_config/heute",
        body={"update_attributes": {"alias": "renamed"}},
        api_version=api_version,
        headers={"If-Match": "*"},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.NOT_FOUND)


@pytest.mark.usefixtures("with_host")
@pytest.mark.parametrize(
    "roles, pw_attempt, expected_existing, expected_missing",
    [
        ([], "correctpassword", HTTPStatus.NOT_FOUND, HTTPStatus.NOT_FOUND),
        ([], "wrong", HTTPStatus.UNAUTHORIZED, HTTPStatus.UNAUTHORIZED),
        (["admin"], "correctpassword", HTTPStatus.OK, HTTPStatus.NOT_FOUND),
        (["admin"], "wrong", HTTPStatus.UNAUTHORIZED, HTTPStatus.UNAUTHORIZED),
    ],
)
def test_show_host_permission_enforcement(
    clients: ClientRegistry,
    roles: list[str],
    pw_attempt: str,
    expected_existing: int,
    expected_missing: int,
) -> None:
    """Permissions on GET /objects/host_config/{host_name} must always be enforced.

    Test all Checkmk built-in roles, a roleless user, a non-existent user, and the admin baseline.
    Admin is the only role permitted to read a host. All other attempts must return a 404 error.
    This ensures that unauthorized users cannot verify if a host exists
    """
    # Built-in roles in from cmk/gui/config.py
    clients.User.create(
        username="username",
        fullname="fullname",
        customer=None,
        roles=roles,
        contactgroups=[],
        auth_option={"auth_type": "password", "password": "correctpassword"},
    )

    existing_host = "heute"  # created by the with_host fixture
    non_existing_host = "host_that_does_not_exist"

    clients.HostConfig.set_credentials("username", pw_attempt)

    resp_existing = clients.HostConfig.request(
        "get",
        url=f"/objects/host_config/{existing_host}",
        expect_ok=False,
    )
    assert resp_existing.status_code == expected_existing

    resp_missing = clients.HostConfig.request(
        "get",
        url=f"/objects/host_config/{non_existing_host}",
        expect_ok=False,
    )
    assert resp_missing.status_code == expected_missing


def test_openapi_list_hosts_does_not_show_inaccessible_hosts(
    clients: ClientRegistry,
) -> None:
    clients.ContactGroup.create(name="does_not_see_everything", alias="does_not_see_everything")
    clients.User.create(
        username="unable_to_see_all_host",
        fullname="unable_to_see_all_host",
        customer=None,
        contactgroups=["does_not_see_everything"],
        auth_option={"auth_type": "password", "password": "supersecretish"},
    )

    clients.HostConfig.create(
        host_name="should_be_visible",
        attributes={"contactgroups": {"groups": ["does_not_see_everything"], "use": True}},
    )
    clients.HostConfig.create(
        host_name="should_not_be_invisible",
    )

    clients.Host.set_credentials("unable_to_see_all_host", "supersecretish")
    resp = clients.HostConfig.get_all()
    host_names = [entry["id"] for entry in resp.json["value"]]
    assert "should_be_visible" in host_names
    assert "should_not_be_invisible" not in host_names


@time_machine.travel(datetime.datetime.fromisoformat("1998-02-09T00:00:00+00:00"), tick=False)
def test_openapi_effective_attributes_are_transformed_on_their_way_out_regression(
    clients: ClientRegistry, with_admin: tuple[str, str]
) -> None:
    """We take 'meta_data' as the example attributes, it's a CheckmkTuple type that is stored as a
    tuple in the .mk files, but read and written as a dict in the REST API."""

    username, password = with_admin
    # We can't use the 'with_host' fixture, because time won't be frozen when it's created.
    clients.HostConfig.set_credentials(username, password)

    clients.HostConfig.create("test_host")

    resp_with_effective_attributes = clients.HostConfig.get(
        host_name="test_host", effective_attributes=True
    )
    resp_without_effective_attributes = clients.HostConfig.get(host_name="test_host")
    assert resp_with_effective_attributes.json["extensions"]["effective_attributes"][
        "meta_data"
    ] == {
        "created_at": "1998-02-09T00:00:00+00:00",
        "updated_at": "1998-02-09T00:00:00+00:00",
        "created_by": username,
    }  # should not be the tuple stored in the .mk files, but a nice, readable dict
    assert (
        resp_with_effective_attributes.json["extensions"]["effective_attributes"]["meta_data"]
        == resp_without_effective_attributes.json["extensions"]["attributes"]["meta_data"]
    )

    resp_with_effective_attributes = clients.HostConfig.get_all(effective_attributes=True)
    resp_without_effective_attributes = clients.HostConfig.get_all()
    assert resp_with_effective_attributes.json["value"][0]["extensions"]["effective_attributes"][
        "meta_data"
    ] == {
        "created_at": "1998-02-09T00:00:00+00:00",
        "updated_at": "1998-02-09T00:00:00+00:00",
        "created_by": username,
    }  # should not be the tuple stored in the .mk files, but a nice, readable dict
    assert (
        resp_with_effective_attributes.json["value"][0]["extensions"]["effective_attributes"][
            "meta_data"
        ]
        == resp_without_effective_attributes.json["value"][0]["extensions"]["attributes"][
            "meta_data"
        ]
    )


def test_move_to_folder_with_different_contact_group(clients: ClientRegistry) -> None:
    clients.ContactGroup.create(
        name="test_contact_group",
        alias="cg_alias",
    )

    clients.User.create(
        username="user1",
        fullname="user1_fullname",
        contactgroups=["test_contact_group"],
        auth_option={
            "auth_type": "password",
            "password": "asflkjas^asf@adf%5Ah!@%^sfadf",
        },
        roles=["user"],
    )

    clients.Folder.create(
        folder_name="Folder1",
        title="Folder1",
        parent="/",
        attributes={"contactgroups": {"groups": ["test_contact_group"]}},
    )

    clients.Folder.create(
        folder_name="Folder2",
        title="Folder2",
        parent="/",
    )  # no contact group set

    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/Folder1",
    )

    clients.HostConfig.set_credentials(
        username="user1",
        password="asflkjas^asf@adf%5Ah!@%^sfadf",
    )

    resp = clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/Folder2",
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.FORBIDDEN)
    assert resp.json["title"] == "Permission denied"
    assert resp.json["detail"] == "You lack the permissions to move host TestHost1 to ~Folder2."


def test_move_from_folder_with_different_contact_group(clients: ClientRegistry) -> None:
    # Create test contact group
    clients.ContactGroup.create(
        name="test_contact_group",
        alias="cg_alias",
    )

    # Create folder, no contact group
    clients.Folder.create(
        folder_name="Folder1",
        title="Folder1",
        parent="/",
    )  # no contact group set

    # Create folder with test contact group
    clients.Folder.create(
        folder_name="Folder2",
        title="Folder2",
        parent="/",
        attributes={"contactgroups": {"groups": ["test_contact_group"]}},
    )

    # Create host in Folder 1, no contact group
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/Folder1",
    )

    # Create test user with role = user
    clients.User.create(
        username="user1",
        fullname="user1_fullname",
        contactgroups=["test_contact_group"],
        auth_option={
            "auth_type": "password",
            "password": "asflkjas^asf@adf%5Ah!@%^sfadf",
        },
        roles=["user"],
    )

    # Set test client's credentials to test user
    clients.User.set_credentials(
        username="user1",
        password="asflkjas^asf@adf%5Ah!@%^sfadf",
    )

    # Try to move the test host to folder2
    resp = clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/Folder2",
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.FORBIDDEN)
    assert resp.json["title"] == "Permission denied"
    assert resp.json["detail"] == "You lack the permissions to move host TestHost1 to ~Folder2."


def test_move_host_different_contact_group(clients: ClientRegistry) -> None:
    clients.ContactGroup.create(
        name="test_contact_group_1",
        alias="cg_alias1",
    )
    clients.ContactGroup.create(
        name="test_contact_group2",
        alias="cg_alias2",
    )
    clients.Folder.create(
        folder_name="Folder1",
        title="Folder1",
        parent="/",
        attributes={"contactgroups": {"groups": ["test_contact_group_1"]}},
    )

    clients.Folder.create(
        folder_name="Folder2",
        title="Folder2",
        parent="/",
        attributes={"contactgroups": {"groups": ["test_contact_group_1"]}},
    )
    # User has access to both folders (same contact group)
    clients.User.create(
        username="user1",
        fullname="user1_fullname",
        contactgroups=["test_contact_group_1"],
        auth_option={
            "auth_type": "password",
            "password": "asflkjas^asf@adf%5Ah!@%^sfadf",
        },
        roles=["user"],
    )

    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/Folder1",
        attributes={"contactgroups": {"groups": ["test_contact_group2"]}},
    )

    # Switch to the test user created above who only has access to test_contact_group1
    clients.HostConfig.set_credentials(
        username="user1",
        password="asflkjas^asf@adf%5Ah!@%^sfadf",
    )

    # Move the Host
    clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/Folder2",
    )


def test_move_host_to_the_same_folder(clients: ClientRegistry) -> None:
    clients.Folder.create(
        folder_name="Folder1",
        title="Folder1",
        parent="/",
    )
    clients.HostConfig.create(
        host_name="TestHost1",
        folder="/Folder1",
    )

    resp = clients.HostConfig.move(
        host_name="TestHost1",
        target_folder="/Folder1",
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    resp.json["title"] = "Invalid move action"


@pytest.mark.usefixtures("request_context", "custom_host_attribute")
def test_openapi_host_config_effective_attributes_includes_custom_attributes_regression(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="test_host", attributes={"foo": "blub"})

    resp = clients.HostConfig.get("test_host", effective_attributes=True)
    assert resp.json["extensions"]["effective_attributes"]["foo"] == "blub"


def test_openapi_host_config_effective_attributes_includes_tags_regression(
    clients: ClientRegistry,
) -> None:
    clients.HostTagGroup.create(ident="foo", title="foo", tags=[{"id": "bar", "title": "bar"}])
    clients.HostConfig.create(host_name="test_host", attributes={"tag_foo": "bar"})

    resp = clients.HostConfig.get("test_host", effective_attributes=True)
    assert resp.json["extensions"]["effective_attributes"]["tag_foo"] == "bar"


def test_openapi_host_config_effective_attributes_labels_from_parent_folder(
    clients: ClientRegistry,
) -> None:
    """Tests inheritance of host labels from parent folder"""
    clients.Folder.create(
        folder_name="test_folder",
        title="Test folder",
        parent="/",
        attributes={"labels": {"foo1": "bar1"}},
    )
    clients.HostConfig.create(
        host_name="test_host",
        attributes={"labels": {"foo2": "bar2"}},
        folder="/test_folder",
    )

    resp = clients.HostConfig.get("test_host", effective_attributes=True)
    assert resp.json["extensions"]["effective_attributes"]["labels"] == {
        "foo1": "bar1",
        "foo2": "bar2",
    }
    assert resp.json["extensions"]["attributes"]["labels"] == {
        "foo2": "bar2",
    }


def test_openapi_host_config_correct_contactgroup_default(
    clients: ClientRegistry, with_admin: tuple[str, str]
) -> None:
    username, password = with_admin
    clients.HostConfig.set_credentials(username, password)

    clients.HostConfig.create(host_name="localhost")
    resp = clients.HostConfig.get(host_name="localhost", effective_attributes=True)

    assert "contactgroups" not in resp.json["extensions"]["attributes"]
    assert resp.json["extensions"]["effective_attributes"]["contactgroups"] == {
        "groups": [],
        "recurse_perms": False,
        "recurse_use": False,
        "use": False,
        "use_for_services": False,
    }


@time_machine.travel(datetime.datetime.fromisoformat("2022-11-05T00:00:00+00:00"), tick=False)
@pytest.mark.usefixtures("test_edition")
def test_openapi_host_config_effective_attributes_includes_all_host_attributes_regression(
    clients: ClientRegistry, with_admin: tuple[str, str]
) -> None:
    username, password = with_admin
    clients.HostConfig.set_credentials(username, password)

    clients.HostConfig.create(host_name="heute")
    resp = clients.HostConfig.get(host_name="heute", effective_attributes=True)

    # all keys in 'attributes' have to be present in 'effective_attributes' as well
    assert set(resp.json["extensions"]["attributes"]) <= set(
        resp.json["extensions"]["effective_attributes"]
    )

    expected: dict[str, object] = {
        "additional_ipv4addresses": [],
        "additional_ipv6addresses": [],
        "alias": "",
        "contactgroups": {
            "groups": [],
            "recurse_perms": False,
            "recurse_use": False,
            "use": False,
            "use_for_services": False,
        },
        "inventory_failed": False,
        "ipaddress": "",
        "ipv6address": "",
        "labels": {},
        "locked_attributes": [],
        "locked_by": {"instance_id": "", "program_id": "", "site_id": "NO_SITE"},
        "management_address": "",
        "management_ipmi_credentials": None,
        "management_protocol": "none",
        "management_snmp_community": None,
        "meta_data": {
            "created_at": "2022-11-05T00:00:00+00:00",
            "created_by": username,
            "updated_at": "2022-11-05T00:00:00+00:00",
        },
        "network_scan": {
            "addresses": [],
            "exclude_addresses": [],
            "scan_interval": 86400,
            "set_ip_address": True,
            "time_allowed": [{"end": "23:59:59", "start": "00:00:00"}],
        },
        "network_scan_result": {
            "end": None,
            "output": "",
            "start": None,
            "state": "running",
        },
        "parents": [],
        "relations": [],
        "site": "NO_SITE",
        "snmp_community": None,
        "tag_address_family": "ip-v4-only",
        "tag_agent": "cmk-agent",
        "tag_piggyback": "auto-piggyback",
        "tag_snmp_ds": "no-snmp",
        "waiting_for_discovery": False,
    }
    assert resp.json["extensions"]["effective_attributes"] == expected, expected


def test_openapi_only_one_edit_action(clients: ClientRegistry) -> None:
    clients.HostConfig.create(
        host_name="test_host",
        folder="/",
        attributes={"ipaddress": "192.168.0.123"},
    )

    expected_error_msg = (
        "This endpoint only allows 1 action (set/update/remove) per call, you specified"
    )

    resp1 = clients.HostConfig.edit(
        host_name="test_host",
        attributes={"ipaddress": "192.168.0.123"},
        update_attributes={"ipaddress": "192.168.0.124"},
        remove_attributes=["tag_foobar"],
        etag=None,
        expect_ok=False,
    )
    resp1.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert expected_error_msg in str(resp1.json)

    resp2 = clients.HostConfig.edit(
        host_name="test_host",
        update_attributes={"ipaddress": "192.168.0.124"},
        remove_attributes=["tag_foobar"],
        etag=None,
        expect_ok=False,
    )
    resp2.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert expected_error_msg in str(resp2.json)

    resp3 = clients.HostConfig.edit(
        host_name="test_host",
        attributes={"ipaddress": "192.168.0.124"},
        update_attributes={"ipaddress": "192.168.0.125"},
        etag=None,
        expect_ok=False,
    )
    resp3.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert expected_error_msg in str(resp3.json)

    resp4 = clients.HostConfig.edit(
        host_name="test_host",
        attributes={"ipaddress": "192.168.0.123"},
        remove_attributes=["tag_foobar"],
        etag=None,
        expect_ok=False,
    )
    resp4.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert expected_error_msg in str(resp4.json)


invalid_host_names = (
    "test_host\\n",
    "test_host\n",
    "test_\nhost",
    "\ntest_host",
)


@pytest.mark.parametrize("host_name", invalid_host_names)
def test_create_host_with_newline_in_the_name(
    clients: ClientRegistry,
    host_name: str,
) -> None:
    resp = clients.HostConfig.create(
        host_name=host_name,
        folder="/",
        attributes={"ipaddress": "192.168.0.123"},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "invalid host address" in str(resp.json["fields"])


def test_create_host_with_too_long_of_a_name(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostConfig.create(
        host_name=255 * "a",
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "host address too long" in str(resp.json["fields"])


def test_bulk_delete_no_entries(clients: ClientRegistry) -> None:
    r = clients.HostConfig.bulk_delete(entries=[], expect_ok=False)
    r.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert any(e["type"] == "too_short" for e in _field_errors(r.json["fields"], "entries")), (
        r.json["fields"]
    )


def test_move_host_between_nested_folders(clients: ClientRegistry) -> None:
    clients.Folder.create(
        folder_name="F1",
        title="f1",
        parent="/",
    )

    clients.Folder.create(
        folder_name="F11",
        title="f11",
        parent="/F1",
    )

    clients.Folder.create(
        folder_name="F111",
        title="f111",
        parent="/F1/F11",
    )

    clients.Folder.create(
        folder_name="F1111",
        title="f1111",
        parent="/F1/F11/F111",
    )

    clients.HostConfig.create(host_name="host1", folder="/")
    clients.HostConfig.move(host_name="host1", target_folder="~F1")
    clients.HostConfig.move(host_name="host1", target_folder="~F1~F11")
    clients.HostConfig.move(host_name="host1", target_folder="~F1~F11~F111")
    clients.HostConfig.move(host_name="host1", target_folder="~F1~F11~F111~F1111")
    clients.HostConfig.move(host_name="host1", target_folder="~F1~F11~F111")
    clients.HostConfig.move(host_name="host1", target_folder="~F1~F11")
    clients.HostConfig.move(host_name="host1", target_folder="~F1")


def test_update_host_parent_must_exist(clients: ClientRegistry) -> None:
    clients.HostConfig.create(host_name="test_host")
    clients.HostConfig.create(host_name="parent_host", attributes={"parents": ["test_host"]})
    resp = clients.HostConfig.edit(
        host_name="test_host",
        update_attributes={"parents": ["non-existent"]},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    errors = _field_errors(resp.json["fields"], "parents")
    assert any(e["type"] == "value_error" and "Host not found" in e["msg"] for e in errors), errors


def test_update_host_parent_must_be_list_of_strings(clients: ClientRegistry) -> None:
    clients.HostConfig.create(host_name="test_host")
    resp = clients.HostConfig.edit(
        host_name="test_host",
        update_attributes={"parents": "wrong-type"},
        expect_ok=False,
    )
    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    errors = _field_errors(resp.json["fields"], "parents")
    assert any(e["type"] == "sequence_str" for e in errors), errors


def test_openapi_create_host_in_folder_with_umlaut(clients: ClientRegistry) -> None:
    folder_name = "ümlaut"
    clients.Folder.create(
        parent="/",
        folder_name=folder_name,
        title=folder_name,
    )
    response = clients.HostConfig.create(host_name="host1", folder=f"~{folder_name}")
    assert response.status_code == HTTPStatus.OK


def test_openapi_list_hosts_with_include_links(clients: ClientRegistry) -> None:
    clients.HostConfig.create(host_name="host1")
    resp = clients.HostConfig.get_all(include_links=True)
    assert len(resp.json["value"][0]["links"])


class TestHostsFilters:
    """Test cases for filtering hosts by various attributes."""

    def test_openapi_hostnames_filter(self, clients: ClientRegistry) -> None:
        clients.HostConfig.bulk_create(
            entries=[
                {"host_name": "host1", "folder": "/"},
                {"host_name": "host2", "folder": "/"},
                {"host_name": "host3", "folder": "/"},
            ]
        )

        resp = clients.HostConfig.get_all(search={"hostnames": ["host1", "host2"]})
        assert {entry["id"] for entry in resp.json["value"]} == {"host1", "host2"}

    def test_openapi_not_matching_site_filter(self, clients: ClientRegistry) -> None:
        clients.HostConfig.bulk_create(
            entries=[
                {
                    "host_name": "host1",
                    "folder": "/",
                    "attributes": {"site": "NO_SITE"},
                },
            ]
        )
        resp = clients.HostConfig.get_all(search={"site": "INVALID_SITE"})
        assert not resp.json["value"]


_BOARD_OF_OS1 = {"kind": "management", "direction": "parent", "host": "os1"}
_OS_HOST_OF_BOARD = {"kind": "management", "direction": "child", "host": "board"}


def _create_board_of_os1(clients: ClientRegistry) -> None:
    clients.HostConfig.create(host_name="os1", folder="/")
    clients.HostConfig.create(
        host_name="board", folder="/", attributes={"alias": "before", "relations": [_BOARD_OF_OS1]}
    )


def _host_attributes(clients: ClientRegistry, host_name: str) -> dict[str, Any]:
    attributes: dict[str, Any] = clients.HostConfig.get(host_name=host_name).json["extensions"][
        "attributes"
    ]
    return attributes


def test_openapi_host_relations_are_shown(clients: ClientRegistry) -> None:
    _create_board_of_os1(clients)

    assert _host_attributes(clients, "board")["relations"] == [_BOARD_OF_OS1]


def test_openapi_host_relations_are_written_to_the_related_host_on_create(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    assert _host_attributes(clients, "os1")["relations"] == [_OS_HOST_OF_BOARD]


def test_openapi_host_relations_are_written_to_the_related_host_on_bulk_create(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="os1", folder="/")

    clients.HostConfig.bulk_create(
        entries=[
            {"host_name": "board", "folder": "/", "attributes": {"relations": [_BOARD_OF_OS1]}}
        ]
    )

    assert _host_attributes(clients, "os1")["relations"] == [_OS_HOST_OF_BOARD]


def test_openapi_host_relations_refused_by_bulk_create_leave_the_other_hosts_created(
    clients: ClientRegistry,
) -> None:
    """The related host has to exist already: one created in the same request does not yet."""
    resp = clients.HostConfig.bulk_create(
        entries=[
            {"host_name": "os1", "folder": "/"},
            {"host_name": "board", "folder": "/", "attributes": {"relations": [_BOARD_OF_OS1]}},
        ],
        expect_ok=False,
    ).assert_status_code(HTTPStatus.BAD_REQUEST)

    assert set(resp.json["ext"]["failed_hosts"]) == {"board"}
    assert "relations" not in _host_attributes(clients, "os1")


def test_openapi_host_relations_left_empty_are_accepted_by_bulk_create(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.bulk_create(
        entries=[{"host_name": "board", "folder": "/", "attributes": {"relations": []}}]
    )

    assert "relations" not in _host_attributes(clients, "board")


def test_openapi_host_relations_are_written_to_the_related_host_on_update(
    clients: ClientRegistry,
) -> None:
    clients.HostConfig.create(host_name="os1", folder="/")
    clients.HostConfig.create(host_name="board", folder="/")

    clients.HostConfig.edit(host_name="os1", update_attributes={"relations": [_OS_HOST_OF_BOARD]})

    assert _host_attributes(clients, "board")["relations"] == [_BOARD_OF_OS1]


def test_openapi_host_relations_removed_from_a_host_are_removed_from_the_related_host(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    clients.HostConfig.edit(host_name="board", remove_attributes=["relations"])

    assert "relations" not in _host_attributes(clients, "os1")


def test_openapi_host_relations_not_named_in_a_full_replacement_are_removed(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    clients.HostConfig.edit(host_name="board", attributes={"alias": "after"})

    assert "relations" not in _host_attributes(clients, "os1")


def _break_relations_of_board(clients: ClientRegistry) -> None:
    """Written in Setup directly, as by a manual edit of hosts.mk: the API refuses such a value."""
    clients.HostConfig.create(host_name="board", folder="/")
    board = _tree_from_disk().load_host(HostName("board"))
    board.attributes["relations"] = "not-a-list"  # type: ignore[typeddict-item]
    board.folder().save_hosts(pprint_value=False, acting_user=LoggedInSuperUser())


def test_openapi_host_relations_malformed_refuse_an_update_naming_the_way_out(
    clients: ClientRegistry,
) -> None:
    _break_relations_of_board(clients)

    resp = clients.HostConfig.edit(
        host_name="board", update_attributes={"alias": "after"}, expect_ok=False
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "Store valid ones or remove them." in resp.json["detail"]


def test_openapi_host_relations_malformed_are_replaced_by_removing_them(
    clients: ClientRegistry,
) -> None:
    _break_relations_of_board(clients)

    clients.HostConfig.edit(host_name="board", remove_attributes=["relations"])

    assert "relations" not in _host_attributes(clients, "board")


_LATER_OF_OS1: RelationLink = {"kind": "later", "direction": "parent", "host": HostName("os1")}


def _create_heute_with_a_later_kind(clients: ClientRegistry) -> None:
    """Created in Setup directly: the API refuses a kind this version cannot place."""
    clients.HostConfig.create(host_name="os1", folder="/")
    clients.HostConfig.create(host_name="os2", folder="/")
    _create_host_with_management_board(
        HostAttributes(
            {
                "relations": [
                    _LATER_OF_OS1,
                    {"kind": "management", "direction": "parent", "host": HostName("os2")},
                ]
            }
        )
    )


def _stored_relations_of_heute() -> object:
    return _tree_from_disk().load_host(HostName("heute")).attributes["relations"]


def test_openapi_host_relations_of_a_kind_the_api_does_not_show_are_not_shown(
    clients: ClientRegistry,
) -> None:
    _create_heute_with_a_later_kind(clients)

    assert _host_attributes(clients, "heute")["relations"] == [
        {"kind": "management", "direction": "parent", "host": "os2"}
    ]


def test_openapi_host_relations_of_a_kind_the_api_does_not_show_survive_a_full_replacement(
    clients: ClientRegistry,
) -> None:
    """A later version may have written them; the request cannot have meant to remove them."""
    _create_heute_with_a_later_kind(clients)

    clients.HostConfig.edit(host_name="heute", attributes={"alias": "after"})

    assert _stored_relations_of_heute() == [_LATER_OF_OS1]


def test_openapi_host_relations_of_a_kind_the_api_does_not_show_survive_an_update(
    clients: ClientRegistry,
) -> None:
    _create_heute_with_a_later_kind(clients)

    clients.HostConfig.edit(host_name="heute", update_attributes={"relations": []})

    assert _stored_relations_of_heute() == [_LATER_OF_OS1]


def test_openapi_host_relations_of_a_kind_the_api_does_not_show_survive_removing_relations(
    clients: ClientRegistry,
) -> None:
    _create_heute_with_a_later_kind(clients)

    clients.HostConfig.edit(host_name="heute", remove_attributes=["relations"])

    assert _stored_relations_of_heute() == [_LATER_OF_OS1]
    assert "relations" not in _host_attributes(clients, "os2")


def test_openapi_host_relations_removed_with_other_attributes_keep_the_kinds_not_shown(
    clients: ClientRegistry,
) -> None:
    _create_heute_with_a_later_kind(clients)
    clients.HostConfig.edit(host_name="heute", update_attributes={"alias": "before"})

    clients.HostConfig.edit(host_name="heute", remove_attributes=["relations", "alias"])

    assert _stored_relations_of_heute() == [_LATER_OF_OS1]
    assert "alias" not in _host_attributes(clients, "heute")
    assert "relations" not in _host_attributes(clients, "os2")


@pytest.mark.parametrize(
    "relation",
    [
        pytest.param({"kind": "unknown", "direction": "parent", "host": "os1"}, id="unknown kind"),
        pytest.param(
            {"kind": "management", "direction": "symmetric", "host": "os1"},
            id="direction not of the kind",
        ),
        pytest.param(
            {"kind": "management", "direction": "parent", "host": "missing"}, id="missing host"
        ),
    ],
)
def test_openapi_host_relations_that_cannot_be_mirrored_are_refused(
    clients: ClientRegistry, relation: dict[str, str]
) -> None:
    clients.HostConfig.create(host_name="os1", folder="/")

    clients.HostConfig.create(
        host_name="board", folder="/", attributes={"relations": [relation]}, expect_ok=False
    ).assert_status_code(HTTPStatus.BAD_REQUEST)


def test_openapi_host_relations_removed_by_bulk_update_are_removed_from_the_related_host(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    clients.HostConfig.bulk_edit(
        entries=[{"host_name": "board", "remove_attributes": ["relations"]}]
    )

    assert "relations" not in _host_attributes(clients, "os1")


def test_openapi_host_relations_of_a_kind_the_api_does_not_show_survive_removing_them_in_bulk(
    clients: ClientRegistry,
) -> None:
    _create_heute_with_a_later_kind(clients)

    clients.HostConfig.bulk_edit(
        entries=[{"host_name": "heute", "remove_attributes": ["relations"]}]
    )

    assert _stored_relations_of_heute() == [_LATER_OF_OS1]
    assert "relations" not in _host_attributes(clients, "os2")


def test_openapi_host_relations_refused_by_bulk_update_leave_only_that_host_alone(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)
    clients.HostConfig.create(host_name="os2", folder="/")
    missing_board = {"kind": "management", "direction": "child", "host": "missing"}

    resp = clients.HostConfig.bulk_edit(
        entries=[
            {"host_name": "os2", "update_attributes": {"relations": [missing_board]}},
            {"host_name": "board", "update_attributes": {"alias": "after"}},
        ],
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert list(resp.json["ext"]["failed_hosts"]) == ["os2"]
    assert "relations" not in _host_attributes(clients, "os2")
    assert _host_attributes(clients, "board")["alias"] == "after"


def test_openapi_host_relations_restated_unchanged_in_bulk_are_accepted(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    clients.HostConfig.bulk_edit(
        entries=[
            {
                "host_name": "board",
                "update_attributes": {"alias": "after", "relations": [_BOARD_OF_OS1]},
            }
        ]
    )

    assert _host_attributes(clients, "board")["alias"] == "after"


def test_openapi_host_relations_added_by_bulk_update_are_written_to_the_related_host(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)
    clients.HostConfig.create(host_name="os2", folder="/")
    board_of_os2 = {"kind": "management", "direction": "parent", "host": "os2"}

    clients.HostConfig.bulk_edit(
        entries=[
            {
                "host_name": "board",
                "update_attributes": {"relations": [_BOARD_OF_OS1, board_of_os2]},
            }
        ]
    )

    assert _host_attributes(clients, "os2")["relations"] == [_OS_HOST_OF_BOARD]


def test_openapi_host_relations_not_named_in_a_full_replacement_in_bulk_are_removed(
    clients: ClientRegistry,
) -> None:
    _create_board_of_os1(clients)

    clients.HostConfig.bulk_edit(entries=[{"host_name": "board", "attributes": {"alias": "after"}}])

    assert "relations" not in _host_attributes(clients, "os1")


def test_openapi_built_in_host_attributes_in_sync() -> None:
    known_exceptions = [
        "meta_data",
        "network_scan_result",
        "bake_agent_package",
        "cmk_agent_connection",
        "relations",
    ]

    assert set(BuiltInHostAttributes.__annotations__) == set(
        list(BaseHostAttribute().fields.keys()) + known_exceptions
    )


def test_openapi_built_in_tag_groups_in_sync() -> None:
    built_in_tag_group_keys = {
        "tag_" + tag_group.id for tag_group in BuiltinTagConfig().get_tag_groups()
    }
    assert built_in_tag_group_keys == set(BuiltInHostTagGroups.__annotations__)
    assert built_in_tag_group_keys == set(BaseHostTagGroup().fields.keys())


@pytest.mark.skipif(
    version.edition(paths.omd_root) in EDITIONS_ULTIMATE_PLUS,
    reason="The relay attribute is available to Ultimate+ editions.",
)
class TestHostConfigWithRelayAttribute:
    """Test that the 'relay' host attribute is not available for other editions"""

    def test_create_host_with_relay_attribute(self, clients: ClientRegistry) -> None:
        with pytest.raises(RestApiException) as excinfo:
            clients.HostConfig.create(
                host_name="host_with_relay",
                attributes={"relay": "relay1"},
            )
        assert excinfo.value.response.status_code == HTTPStatus.BAD_REQUEST

    def test_update_host_relay_attribute(self, clients: ClientRegistry) -> None:
        clients.HostConfig.create(host_name="host_to_update_relay")
        with pytest.raises(RestApiException) as excinfo:
            clients.HostConfig.edit(
                host_name="host_to_update_relay",
                attributes={"relay": "relay1"},
                etag=None,
            )
        assert excinfo.value.response.status_code == HTTPStatus.BAD_REQUEST


def test_openapi_host_config_refuses_a_new_management_board(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostConfig.create(
        folder="/",
        host_name="heute",
        attributes={"management_protocol": "snmp"},
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "management_protocol" in resp.json["detail"]


@pytest.mark.usefixtures("with_host")
def test_openapi_host_config_refuses_a_management_board_on_an_existing_host(
    clients: ClientRegistry,
) -> None:
    resp = clients.HostConfig.edit(
        host_name="heute",
        update_attributes={"management_address": "127.0.0.1"},
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "management_address" in resp.json["detail"]


@pytest.mark.parametrize(
    "name, value",
    [
        pytest.param("management_protocol", "ipmi", id="changed"),
        pytest.param("management_address", "127.0.0.1", id="completed"),
    ],
)
def test_openapi_host_config_edits_an_existing_management_board(
    clients: ClientRegistry, name: str, value: str
) -> None:
    _create_host_with_management_board(HostAttributes({"management_protocol": "snmp"}))

    clients.HostConfig.edit(host_name="heute", update_attributes={name: value}).assert_status_code(
        HTTPStatus.OK
    )

    resp = clients.HostConfig.get("heute")
    assert resp.json["extensions"]["attributes"][name] == value


def test_openapi_host_config_removes_an_existing_management_board(
    clients: ClientRegistry,
) -> None:
    _create_host_with_management_board(HostAttributes({"management_protocol": "snmp"}))

    clients.HostConfig.edit(
        host_name="heute", remove_attributes=["management_protocol"]
    ).assert_status_code(HTTPStatus.OK)

    resp = clients.HostConfig.get("heute")
    assert "management_protocol" not in resp.json["extensions"]["attributes"]


@pytest.mark.usefixtures("with_host")
def test_openapi_host_config_bulk_update_refuses_a_new_management_board_as_a_whole(
    clients: ClientRegistry,
) -> None:
    """A host with several entries is refused before any of them is applied."""
    resp = clients.HostConfig.bulk_edit(
        entries=[
            {"host_name": "heute", "update_attributes": {"alias": "changed"}},
            {"host_name": "heute", "update_attributes": {"management_address": "127.0.0.1"}},
        ],
        expect_ok=False,
    )

    resp.assert_status_code(HTTPStatus.BAD_REQUEST)
    assert "heute" in resp.json["ext"]["failed_hosts"]
    assert clients.HostConfig.get("heute").json["extensions"]["attributes"].get("alias") != (
        "changed"
    )
