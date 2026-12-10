#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cmk.agent_based.v2 import (
    CheckPlugin,
    CheckResult,
    DiscoveryResult,
    Result,
    Service,
    SimpleSNMPSection,
    SNMPTree,
    State,
    StringTable,
)
from cmk.plugins.checkpoint.lib import DETECT

tunnel_states = {
    "3": "Active",
    "4": "Destroy",
    "129": "Idle",
    "130": "Phase1",
    "131": "Down",
    "132": "Init",
}


@dataclass(frozen=True)
class TunnelState:
    sub_tunnel: str | None
    code: str

    @classmethod
    def parse_all(cls, raw: str) -> Sequence[TunnelState]:
        return [cls.parse(part) for part in raw.split(",")]

    @classmethod
    def parse(cls, raw: str) -> TunnelState:
        if ":" not in raw:
            return cls(sub_tunnel=None, code=raw.strip())
        sub_tunnel, code = raw.rsplit(":", 1)
        return cls(sub_tunnel=sub_tunnel.strip(), code=code.strip())

    def result(self, params: Mapping[str, int]) -> Result:
        prefix = "" if self.sub_tunnel is None else f"{self.sub_tunnel}: "
        state_name = tunnel_states.get(self.code)
        if state_name is None:
            return Result(
                state=State.UNKNOWN, summary=f"{prefix}Unknown tunnel status: {self.code}"
            )
        return Result(state=State(params[state_name]), summary=f"{prefix}{state_name}")


Section = Mapping[str, Sequence[TunnelState]]


def parse_checkpoint_tunnels(string_table: StringTable) -> Section:
    section: dict[str, Sequence[TunnelState]] = {}
    for peer, status in string_table:
        section.setdefault(peer, TunnelState.parse_all(status))
    return section


def discover_checkpoint_tunnels(section: Section) -> DiscoveryResult:
    for peer in section:
        yield Service(item=peer)


def check_checkpoint_tunnels(item: str, params: Mapping[str, int], section: Section) -> CheckResult:
    for tunnel_state in section.get(item, []):
        yield tunnel_state.result(params)


snmp_section_checkpoint_tunnels = SimpleSNMPSection(
    name="checkpoint_tunnels",
    detect=DETECT,
    fetch=SNMPTree(
        base=".1.3.6.1.4.1.2620.500.9002.1",
        oids=["2", "3"],
    ),
    parse_function=parse_checkpoint_tunnels,
)


check_plugin_checkpoint_tunnels = CheckPlugin(
    name="checkpoint_tunnels",
    service_name="Tunnel %s",
    discovery_function=discover_checkpoint_tunnels,
    check_function=check_checkpoint_tunnels,
    check_ruleset_name="checkpoint_tunnels",
    check_default_parameters={
        "Active": 0,
        "Destroy": 1,
        "Idle": 0,
        "Phase1": 2,
        "Down": 2,
        "Init": 1,
    },
)
