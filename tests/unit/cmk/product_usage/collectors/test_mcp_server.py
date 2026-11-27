#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from pathlib import Path

import cmk.product_usage.collectors.mcp_server as mcp_server_collector
from cmk.product_usage.schema import McpServerData


def test_mcp_server_is_reported_activated_when_the_site_setting_is_on(tmp_path: Path) -> None:
    _write_site_conf(tmp_path, "CONFIG_MCP_SERVER='on'\n")

    data = mcp_server_collector.collect(tmp_path)

    assert data == McpServerData(is_enabled=True)


def test_mcp_server_is_reported_off_when_the_site_setting_is_off(tmp_path: Path) -> None:
    _write_site_conf(tmp_path, "CONFIG_MCP_SERVER='off'\n")

    data = mcp_server_collector.collect(tmp_path)

    assert data == McpServerData(is_enabled=False)


def test_mcp_server_is_not_reported_without_the_site_setting(tmp_path: Path) -> None:
    _write_site_conf(tmp_path, "CONFIG_APACHE_TCP_PORT='5000'\n")

    data = mcp_server_collector.collect(tmp_path)

    assert data is None


def _write_site_conf(omd_root: Path, content: str) -> None:
    site_conf = omd_root / "etc" / "omd" / "site.conf"
    site_conf.parent.mkdir(parents=True, exist_ok=True)
    site_conf.write_text(content)
