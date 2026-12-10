#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import pytest

from cmk.ccc.hostaddress import HostName, Hosts
from cmk.checkengine.checker_helper_config import (
    configured_cluster_nodes,
    PackedConfigGenerator,
    PackedConfigStore,
)


class TestPackedConfigStore:
    @pytest.fixture()
    def store(self, tmp_path: Path) -> PackedConfigStore:
        return PackedConfigStore.from_serial(tmp_path)

    def test_read_not_existing_file(self, store: PackedConfigStore) -> None:
        with pytest.raises(FileNotFoundError):
            store.read()

    def test_write(self, store: PackedConfigStore, tmp_path: Path) -> None:
        precompiled_check_config = tmp_path / "precompiled_check_config.mk"
        assert not precompiled_check_config.exists()

        store.write({"abc": 1})

        assert precompiled_check_config.exists()
        assert store.read() == {"abc": 1}


def test_packed_config_has_all_nodes_of_a_cluster() -> None:
    cluster, online, offline = HostName("cluster"), HostName("online"), HostName("offline")
    generator = PackedConfigGenerator(
        Hosts(
            hosts=(online, offline),
            clusters={cluster: (online, offline)},
            shadow_hosts=(),
            host_paths={},
        ),
        {"clusters": {cluster: [online, offline]}},
        is_online=lambda host_name: host_name != offline,
        is_active=lambda _host_name: True,
    )

    packed_config = generator.generate()

    assert configured_cluster_nodes(packed_config) == {cluster: (online, offline)}


@pytest.mark.parametrize(
    "nodes",
    [
        pytest.param([("cluster", ("node",))], id="no mapping"),
        pytest.param({"cluster": "node"}, id="nodes not a tuple"),
        pytest.param({"cluster": (42,)}, id="node not a host name"),
    ],
)
def test_packed_config_refuses_malformed_cluster_nodes(nodes: object) -> None:
    with pytest.raises(ValueError):
        configured_cluster_nodes({"configured_cluster_nodes": nodes})
