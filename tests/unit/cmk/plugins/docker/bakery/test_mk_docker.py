#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from cmk.bakery.v2 import OS, Plugin, PluginConfig
from cmk.plugins.docker.bakery.mk_docker import bakery_plugin_mk_docker


def _files(conf: Mapping[str, object]) -> Sequence[object]:
    return list(
        bakery_plugin_mk_docker.files_function(bakery_plugin_mk_docker.parameter_parser(conf))
    )


def _config_lines(files: Iterable[object]) -> list[str]:
    (config,) = (f for f in files if isinstance(f, PluginConfig))
    return list(config.lines)


def test_sync_deployment_deploys_the_plugin_and_its_config() -> None:
    assert _files({"deployment": ("sync", None)}) == [
        Plugin(base_os=OS.LINUX, source=Path("mk_docker.py"), interval=None),
        PluginConfig(
            base_os=OS.LINUX,
            lines=["[DOCKER]", "# skip_sections: no sections skipped", "container_id: short"],
            target=Path("docker.cfg"),
            include_header=True,
        ),
    ]


def test_cached_deployment_runs_the_plugin_in_whole_seconds() -> None:
    (plugin,) = (f for f in _files({"deployment": ("cached", 3000.0)}) if isinstance(f, Plugin))
    assert plugin.interval == 3000


def test_do_not_deploy_deploys_nothing() -> None:
    assert not _files({"deployment": ("do_not_deploy", None)})


def test_skipped_node_and_container_sections_are_joined() -> None:
    lines = _config_lines(
        _files(
            {
                "deployment": ("sync", None),
                "node": ["docker_node_info"],
                "containers": ["docker_container_labels", "docker_container_mem"],
            }
        )
    )
    assert "skip_sections: docker_node_info,docker_container_labels,docker_container_mem" in lines


def test_container_id_and_base_url_are_configured() -> None:
    lines = _config_lines(
        _files(
            {
                "deployment": ("sync", None),
                "container_id": "long",
                "base_url": "unix://var/run/docker.sock",
            }
        )
    )
    assert lines[-2:] == ["container_id: long", "base_url: unix://var/run/docker.sock"]


def test_fractional_persist_period_is_written_in_whole_seconds() -> None:
    lines = _config_lines(
        _files({"deployment": ("sync", None), "persist_period_node_disk_usage": 90.5})
    )
    assert lines[-1] == "persist_period_node_disk_usage: 90"
