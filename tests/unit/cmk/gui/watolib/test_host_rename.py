#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: ARG001  # Unused fixtures are needed for setup side effects

import io
import logging
import os
import shutil
import threading
from collections.abc import Iterator

import pytest
from _pytest.monkeypatch import MonkeyPatch

from cmk.ccc.hostaddress import HostName
from cmk.ccc.site import SiteId
from cmk.ccc.user import UserId
from cmk.gui.background_job.job._interface import BackgroundProcessInterface
from cmk.gui.logged_in import user
from cmk.gui.utils.host_relations import ResolvedRelation
from cmk.gui.watolib import check_mk_automations
from cmk.gui.watolib.host_attributes import HostAttributes
from cmk.gui.watolib.host_relations import ResolvedRelations
from cmk.gui.watolib.host_relations_export import read_host_relations, relations_export_path
from cmk.gui.watolib.host_rename import perform_rename_hosts
from cmk.gui.watolib.hosts_and_folders import FolderTree
from cmk.gui.watolib.pending_changes import NoopPendingChangesStore, PendingChanges
from cmk.gui.wsgi.app import gui_context
from cmk.livestatus_client import (
    SiteConfiguration,
    SiteConfigurations,
)
from cmk.utils.redis import disable_redis

_SITE_CONFIGS = SiteConfigurations(
    {
        SiteId("NO_SITE"): SiteConfiguration(
            id=SiteId("NO_SITE"),
            alias="Local site NO_SITE",
            socket=("local", None),
            disable_wato=True,
            disabled=False,
            insecure=False,
            url_prefix="/NO_SITE/",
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
    }
)


def _noop_pending_changes() -> PendingChanges:
    return PendingChanges(
        activation_sites=SiteConfigurations({}),
        local_site=SiteId("NO_SITE"),
        acting_user=None,
        store=NoopPendingChangesStore(),
        hooks=(),
    )


@pytest.fixture
def test_env(
    monkeypatch: MonkeyPatch,
    with_admin_login: UserId,
    tree: FolderTree,
) -> Iterator[None]:
    monkeypatch.setattr(
        check_mk_automations,
        "check_mk_local_automation_serialized",
        lambda **_: ("", "[{}]"),
    )

    with disable_redis():
        yield

    shutil.rmtree(tree.root_folder().filesystem_path(), ignore_errors=True)
    os.makedirs(tree.root_folder().filesystem_path())


@pytest.mark.parametrize(
    "hosts_to_create,renamings,expected_hosts,expected_clusters",
    [
        pytest.param(
            [
                (HostName("host1"), {}, None),
                (HostName("host2"), {}, None),
            ],
            [
                (HostName("host1"), HostName("new_host1")),
                (HostName("host2"), HostName("new_host2")),
            ],
            {"new_host1", "new_host2"},
            {},
            id="rename two hosts",
        ),
        pytest.param(
            [
                (HostName("host1"), {}, None),
                (HostName("host2"), {}, None),
                (HostName("cluster_host"), {}, [HostName("host1"), HostName("host2")]),
            ],
            [(HostName("host1"), HostName("new_host1"))],
            {"new_host1", "host2", "cluster_host"},
            {"cluster_host": {"new_host1", "host2"}},
            id="rename one host in cluster",
        ),
        pytest.param(
            [
                (HostName("host1"), {}, None),
                (HostName("host2"), {}, None),
                (HostName("cluster_host"), {}, [HostName("host1"), HostName("host2")]),
            ],
            [
                (HostName("host1"), HostName("new_host1")),
                (HostName("cluster_host"), HostName("new_cluster_host")),
            ],
            {"new_host1", "host2", "new_cluster_host"},
            {"new_cluster_host": {"new_host1", "host2"}},
            id="rename host then rename cluster",
        ),
        pytest.param(
            [
                (HostName("host1"), {}, None),
                (HostName("host2"), {}, None),
                (HostName("cluster_host"), {}, [HostName("host1"), HostName("host2")]),
            ],
            [
                (HostName("cluster_host"), HostName("new_cluster_host")),
                (HostName("host1"), HostName("new_host1")),
            ],
            {"new_host1", "host2", "new_cluster_host"},
            {"new_cluster_host": {"new_host1", "host2"}},
            id="rename cluster then rename host",
        ),
    ],
)
@pytest.mark.parametrize("use_subfolder", [True, False])
@pytest.mark.usefixtures("test_env")
def test_rename_host(
    use_subfolder: bool,
    hosts_to_create: list[tuple[HostName, HostAttributes, list[HostName] | None]],
    renamings: list[tuple[HostName, HostName]],
    expected_hosts: set[str],
    expected_clusters: dict[str, set[str]],
    tree: FolderTree,
) -> None:
    # GIVEN
    with open("/dev/null", "w") as progress_update:
        job_interface = BackgroundProcessInterface(
            "",
            "",
            logging.getLogger(),
            threading.Event(),
            lambda x: gui_context(),  # noqa: ARG005
            progress_update,
        )
        if use_subfolder:
            folder = tree.root_folder().create_subfolder(
                "some_subfolder",
                "Some Subfolder",
                {},
                pprint_value=False,
                pending_changes=_noop_pending_changes(),
                acting_user=user,
            )
        else:
            folder = tree.root_folder()
        folder.create_hosts(
            hosts_to_create,
            pprint_value=False,
            pending_changes=_noop_pending_changes(),
            acting_user=user,
        )

        # WHEN
        perform_rename_hosts(
            tree,
            renamings=[(folder, old, new) for old, new in renamings],
            job_interface=job_interface,
            custom_user_attributes=[],
            user_connections=[],
            site_configs=_SITE_CONFIGS,
            pending_changes=_noop_pending_changes(),
            pprint_value=False,
            use_git=False,
            debug=False,
        )

    # THEN
    # The folder._hosts is not cleared by the cache invalidation but even if, it
    # would not be invalidated everywhere as not every folder object is in the
    # subfolder hierarchy of the root folder.
    #
    # This also caused the bug in the first place: The cluster renaming
    # created its hosts/folders from Hosts.all() which was not affected by
    # the cache invalidation of _rename_host_in_folder as expected.
    folder._hosts = None  # noqa: SLF001
    hosts = folder.hosts()
    assert set(hosts) == expected_hosts
    for cluster, expected_nodes in expected_clusters.items():
        nodes = hosts[HostName(cluster)].cluster_nodes()
        assert nodes is not None
        assert set(nodes) == expected_nodes


def _rename_os1_to_os2(tree: FolderTree) -> None:
    perform_rename_hosts(
        tree,
        renamings=[(tree.root_folder(), HostName("os1"), HostName("os2"))],
        job_interface=BackgroundProcessInterface(
            "",
            "",
            logging.getLogger(),
            threading.Event(),
            lambda x: gui_context(),  # noqa: ARG005
            io.StringIO(),
        ),
        custom_user_attributes=[],
        user_connections=[],
        site_configs=_SITE_CONFIGS,
        pending_changes=_noop_pending_changes(),
        pprint_value=False,
        use_git=False,
        debug=False,
    )


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("management", id="known kind"),
        pytest.param("later", id="kind this version cannot place"),
    ],
)
@pytest.mark.usefixtures("test_env")
def test_rename_host_rewrites_the_relations_pointing_at_it(kind: str, tree: FolderTree) -> None:
    """Both halves of a relation are stored, but only the half sitting on the counterpart names
    the renamed host - so the pass is the same as for a parent definition."""
    folder = tree.root_folder()
    folder.create_hosts(
        [(HostName("os1"), HostAttributes(), None)],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    folder.create_hosts(
        [
            (
                HostName("board"),
                HostAttributes(
                    {"relations": [{"kind": kind, "direction": "parent", "host": HostName("os1")}]}
                ),
                None,
            ),
        ],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )

    _rename_os1_to_os2(tree)

    renamed = tree.root_folder().hosts()[HostName("board")]
    assert renamed.attributes["relations"] == [{"kind": kind, "direction": "parent", "host": "os2"}]


@pytest.mark.usefixtures("test_env")
def test_rename_host_writes_the_folder_of_its_counterparts_once(
    tree: FolderTree, saved_folders: list[frozenset[HostName]]
) -> None:
    """A host with many boards in one big folder must not have that folder rewritten once per
    board."""
    root = tree.root_folder()
    root.create_hosts(
        [(HostName("os1"), HostAttributes(), None)],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    boards = root.create_subfolder(
        "boards",
        "Boards",
        HostAttributes(),
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    boards.create_hosts(
        [
            (
                HostName(f"board{index}"),
                HostAttributes(
                    {
                        "relations": [
                            {"kind": "management", "direction": "parent", "host": HostName("os1")}
                        ]
                    }
                ),
                None,
            )
            for index in range(1, 4)
        ],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    saved_folders.clear()

    _rename_os1_to_os2(tree)

    assert saved_folders.count(frozenset(boards.hosts())) == 1


@pytest.mark.usefixtures("test_env")
def test_rename_host_exports_the_relations_before_the_core_restarts(
    monkeypatch: MonkeyPatch, tree: FolderTree
) -> None:
    """The rename restarts the core by itself and leaves nothing to activate, so the core would
    otherwise keep the relations under the old name."""
    folder = tree.root_folder()
    folder.create_hosts(
        [(HostName("os1"), HostAttributes(), None)],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    folder.create_hosts(
        [
            (
                HostName("board"),
                HostAttributes(
                    {
                        "relations": [
                            {"kind": "management", "direction": "parent", "host": HostName("os1")}
                        ]
                    }
                ),
                None,
            ),
        ],
        pprint_value=False,
        pending_changes=_noop_pending_changes(),
        acting_user=user,
    )
    seen_by_the_core: list[ResolvedRelations] = []

    # The rename calls the automation itself and offers no way to pass it in.
    def restart_core(**_kwargs: object) -> tuple[str, str]:
        seen_by_the_core.append(read_host_relations(relations_export_path()))
        return "", "[{}]"

    monkeypatch.setattr(check_mk_automations, "check_mk_local_automation_serialized", restart_core)

    _rename_os1_to_os2(tree)

    assert seen_by_the_core == [
        {
            HostName("board"): [
                ResolvedRelation(
                    kind="management", direction="parent", host=HostName("os2"), site="NO_SITE"
                )
            ],
            HostName("os2"): [
                ResolvedRelation(
                    kind="management", direction="child", host=HostName("board"), site="NO_SITE"
                )
            ],
        }
    ]
