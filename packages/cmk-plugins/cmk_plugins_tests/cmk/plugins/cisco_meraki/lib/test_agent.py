#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import dataclasses
import re
import time
from collections.abc import Sequence
from datetime import datetime, UTC
from pathlib import Path

import pytest
from pytest import CaptureFixture

from cmk.plugins.cisco_meraki.lib import agent
from cmk.plugins.cisco_meraki.lib.agent import MerakiOrganisation, MerakiRunContext
from cmk.plugins.cisco_meraki.lib.clients import MerakiClient
from cmk.plugins.cisco_meraki.lib.config import _RequiredSections, MerakiConfig
from cmk_plugins_tests.cmk.plugins.cisco_meraki.lib.factories import (
    DeviceFactory,
    RawOrganizationFactory,
    RawUplinkStatusesFactory,
)

from .fakes import FakeMerakiSDK, ForbiddenMerakiSDK

_DEFAULT_ARGS = ["heute", "--apikey", "my-api-key"]


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def patch_storage_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SERVER_SIDE_PROGRAM_STORAGE_PATH", str(tmp_path))


class TestMerakiAgentOutput:
    @pytest.fixture
    def ctx(self) -> MerakiRunContext:
        args = agent.parse_arguments(
            [*_DEFAULT_ARGS, "--no-cache", "--org-id-as-prefix", "--net-id-as-prefix"]
        )
        config = MerakiConfig.build(args)
        client = MerakiClient(FakeMerakiSDK(), config)
        return MerakiRunContext(config=config, client=client)

    def test_no_errors(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        agent.run(ctx)
        assert capsys.readouterr().err == ""

    def test_section_headings(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        agent.run(ctx)

        # NOTE: testing on a set here because there could be duplicate matches with multiple orgs.
        value = set(re.findall(r"<<<cisco_meraki_org_(\w+):sep\(0\)>>>", capsys.readouterr().out))
        expected = {
            "api_response_codes",
            "appliance_uplinks",
            "appliance_vpns",
            "device_info",
            "device_status",
            "device_uplinks_info",
            "licenses_overview",
            "networks",
            "organisations",
            "sensor_readings",
            "wireless_ethernet_statuses",
        }

        assert value == expected

    def test_non_default_sections(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        non_default_sections = {
            "appliance-performance",
            "switch-ports-statuses",
            "wireless-device-statuses",
        }
        updated_ctx = self._update_section_names(ctx, sections=non_default_sections)
        agent.run(updated_ctx)

        # NOTE: testing on a set here because there could be duplicate matches with multiple orgs.
        value = set(re.findall(r"<<<cisco_meraki_org_(\w+):sep\(0\)>>>", capsys.readouterr().out))
        expected = {
            "appliance_performance",
            "device_info",
            "networks",
            "organisations",
            "switch_ports_statuses",
            "wireless_device_statuses",
        }

        assert value == expected

    def test_piggyback_headings(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        agent.run(ctx)

        value = set(re.findall(r"<<<<(\w+-\w+-\w+)>>>>", capsys.readouterr().out))
        # prefixed with org ID and net ID: <org-id>-<net-id>-<device-name>
        expected = {
            "123-net1-dev1",
            "123-net2-dev2",
            "123-net3-sw1",
            "123-net4-wes1",
            "456-wan1-dev3",
            "456-wan2-sw2",
            "456-wan3-wes2",
        }

        assert value == expected

    # TODO: reevaluate this test. It's a bit clunky because some sections are always written.
    def test_section_specified(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        updated_ctx = self._update_section_names(ctx, sections={"licenses-overview"})
        agent.run(updated_ctx)

        value = re.findall(r"<<<cisco_meraki_org_(\w+):sep\(0\)>>>", capsys.readouterr().out)
        expected = ["organisations", "licenses_overview", "networks"]

        assert value == expected

    def test_section_specified_size(
        self, ctx: MerakiRunContext, capsys: CaptureFixture[str]
    ) -> None:
        agent.run(ctx)
        agent_output_all_orgs = capsys.readouterr().out

        updated_ctx = self._update_section_names(ctx, sections={"licenses-overview"})
        agent.run(updated_ctx)
        agent_output_with_org = capsys.readouterr().out

        assert len(agent_output_all_orgs) > len(agent_output_with_org)

    def test_unknown_org(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        updated_ctx = self._update_org_ids(ctx, org_ids=["made-up-org"])
        agent.run(updated_ctx)
        assert capsys.readouterr().out == ""

    def test_org_specified_size(self, ctx: MerakiRunContext, capsys: CaptureFixture[str]) -> None:
        agent.run(ctx)
        agent_output_all_orgs = capsys.readouterr().out

        updated_ctx = self._update_org_ids(ctx, org_ids=["123"])
        agent.run(updated_ctx)
        agent_output_with_org = capsys.readouterr().out

        assert len(agent_output_all_orgs) > len(agent_output_with_org)

    def _update_org_ids(self, ctx: MerakiRunContext, org_ids: Sequence[str]) -> MerakiRunContext:
        patched_config = dataclasses.replace(ctx.config, org_ids=org_ids)
        return dataclasses.replace(ctx, config=patched_config)

    def _update_section_names(self, ctx: MerakiRunContext, sections: set[str]) -> MerakiRunContext:
        patched_required = _RequiredSections.build(sections=sections)
        patched_config = dataclasses.replace(ctx.config, required=patched_required)
        return dataclasses.replace(ctx, config=patched_config)


class TestMerakiOrganizationPiggybackDevice:
    @pytest.fixture
    def meraki_org(self) -> MerakiOrganisation:
        config = MerakiConfig.build(agent.parse_arguments(_DEFAULT_ARGS))
        client = MerakiClient(FakeMerakiSDK(), config)
        org = RawOrganizationFactory.build(id="123", name="Org-123")
        return MerakiOrganisation(config=config, client=client, organisation=org)

    def test_device_not_found(self, meraki_org: MerakiOrganisation) -> None:
        assert meraki_org._get_device_piggyback(serial="xyz", devices_by_serial={}) is None  # noqa: SLF001

    def test_device_name_available(self, meraki_org: MerakiOrganisation) -> None:
        devices_by_serial = {"xyz": DeviceFactory.build(name="dev1")}
        assert meraki_org._get_device_piggyback("xyz", devices_by_serial) == "dev1"  # noqa: SLF001

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "dev1"

        assert value == expected

    def test_fallback_mechanism(self, meraki_org: MerakiOrganisation) -> None:
        devices_by_serial = {"xyz": DeviceFactory.build(name="", productType="switch")}

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "xyz-switch"

        assert value == expected

    def test_fallback_mechanism_no_product_type(self, meraki_org: MerakiOrganisation) -> None:
        devices_by_serial = {"xyz": DeviceFactory.build(name="", productType="")}
        assert meraki_org._get_device_piggyback("xyz", devices_by_serial) is None  # noqa: SLF001

    def test_with_org_id_prefix_configured(self, meraki_org: MerakiOrganisation) -> None:
        meraki_org = self._enable_org_id_as_prefix(meraki_org)
        devices_by_serial = {"xyz": DeviceFactory.build(organization_id="123", name="dev1")}

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "123-dev1"

        assert value == expected

    def test_with_net_id_prefix_configured(self, meraki_org: MerakiOrganisation) -> None:
        meraki_org = self._enable_net_id_as_prefix(meraki_org)
        devices_by_serial = {"xyz": DeviceFactory.build(networkId="net1", name="dev1")}

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "net1-dev1"

        assert value == expected

    def test_with_both_prefixes_configured(self, meraki_org: MerakiOrganisation) -> None:
        meraki_org = self._enable_org_id_as_prefix(meraki_org)
        meraki_org = self._enable_net_id_as_prefix(meraki_org)
        devices_by_serial = {
            "xyz": DeviceFactory.build(organization_id="123", networkId="net1", name="dev1")
        }

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "123-net1-dev1"

        assert value == expected

    def test_with_both_prefixes_configured_but_network_id_value_is_empty(
        self, meraki_org: MerakiOrganisation
    ) -> None:
        meraki_org = self._enable_org_id_as_prefix(meraki_org)
        meraki_org = self._enable_net_id_as_prefix(meraki_org)
        devices_by_serial = {
            "xyz": DeviceFactory.build(organization_id="123", networkId="", name="dev1")
        }

        value = meraki_org._get_device_piggyback("xyz", devices_by_serial)  # noqa: SLF001
        expected = "123-dev1"

        assert value == expected

    def _enable_org_id_as_prefix(self, meraki_org: MerakiOrganisation) -> MerakiOrganisation:
        patched_config = dataclasses.replace(meraki_org.config, org_id_as_prefix=True)
        return dataclasses.replace(meraki_org, config=patched_config)

    def _enable_net_id_as_prefix(self, meraki_org: MerakiOrganisation) -> MerakiOrganisation:
        patched_config = dataclasses.replace(meraki_org.config, net_id_as_prefix=True)
        return dataclasses.replace(meraki_org, config=patched_config)


class TestMerakiOrganizationUsageBySerial:
    @pytest.fixture
    def meraki_org(self) -> MerakiOrganisation:
        config = MerakiConfig.build(agent.parse_arguments(_DEFAULT_ARGS))
        client = MerakiClient(FakeMerakiSDK(), config)
        org = RawOrganizationFactory.build(id="123", name="Org-123")
        return MerakiOrganisation(config=config, client=client, organisation=org)

    def test_usage_is_grouped_by_serial(self, meraki_org: MerakiOrganisation) -> None:
        usage_by_serial = meraki_org._get_usage_by_serial()  # noqa: SLF001

        # Two devices sharing the same interface name ("wan1") must not overwrite each other.
        assert usage_by_serial["S123-1"] == {
            "wan1": {"sent": 100, "received": 200},
            "wan2": {"sent": 100, "received": 200},
        }
        assert usage_by_serial["S123-2"] == {
            "wan1": {"sent": 300, "received": 400},
        }


class TestMerakiOrganizationApplianceUplinks:
    def test_uplink_status_reports_network_name(self) -> None:
        config = MerakiConfig.build(agent.parse_arguments([*_DEFAULT_ARGS, "--no-cache"]))
        org = MerakiOrganisation(
            config=config,
            client=MerakiClient(FakeMerakiSDK(), config),
            organisation=RawOrganizationFactory.build(
                id="123", name="Org-123", api={"enabled": True}
            ),
        )

        uplinks = [s for s in org.query() if s.name == "cisco_meraki_org_appliance_uplinks"]

        assert {s.data["networkName"] for s in uplinks} == {"one"}

    def test_uplink_status_of_unlisted_network_is_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The uplink status refers to a network that the networks query did not return.
        sdk = FakeMerakiSDK()
        monkeypatch.setattr(
            sdk.appliance,
            "getOrganizationApplianceUplinkStatuses",
            lambda *_args, **_kwargs: [
                RawUplinkStatusesFactory.build(networkId="L_unlisted", serial="S123-1")
            ],
        )
        config = MerakiConfig.build(agent.parse_arguments([*_DEFAULT_ARGS, "--no-cache"]))
        org = MerakiOrganisation(
            config=config,
            client=MerakiClient(sdk, config),
            organisation=RawOrganizationFactory.build(
                id="123", name="Org-123", api={"enabled": True}
            ),
        )

        uplinks = [s for s in org.query() if s.name == "cisco_meraki_org_appliance_uplinks"]

        assert [(s.piggyback, s.data["networkName"]) for s in uplinks] == [("dev1", "")]


def test_organisation_without_api_requests_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without any requests in the window the API returns no intervals.
    sdk = FakeMerakiSDK()
    monkeypatch.setattr(
        sdk.organizations,
        "getOrganizationApiRequestsOverviewResponseCodesByInterval",
        lambda *_args, **_kwargs: [],
    )
    config = MerakiConfig.build(agent.parse_arguments([*_DEFAULT_ARGS, "--no-cache"]))
    org = MerakiOrganisation(
        config=config,
        client=MerakiClient(sdk, config),
        organisation=RawOrganizationFactory.build(id="123", name="Org-123", api={"enabled": True}),
    )

    response_codes = [s for s in org.query() if s.name == "cisco_meraki_org_api_response_codes"]

    assert [(s.data["organization_id"], s.data["counts"]) for s in response_codes] == [("123", [])]


def test_forbidden_organisation_requests_do_not_abort_the_agent(
    capsys: CaptureFixture[str],
) -> None:
    config = MerakiConfig.build(agent.parse_arguments([*_DEFAULT_ARGS, "--no-cache"]))

    agent.run(MerakiRunContext(config=config, client=MerakiClient(ForbiddenMerakiSDK(), config)))

    sections = set(re.findall(r"<<<cisco_meraki_org_(\w+):sep\(0\)>>>", capsys.readouterr().out))
    assert sections == {"organisations"}


def test_api_response_codes_are_requested_for_the_last_two_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[tuple[str, str]] = []

    def record_window(*_args: object, t0: str, t1: str, **_kwargs: object) -> list[object]:
        windows.append((t0, t1))
        return []

    sdk = FakeMerakiSDK()
    monkeypatch.setattr(
        sdk.organizations,
        "getOrganizationApiRequestsOverviewResponseCodesByInterval",
        record_window,
    )
    config = MerakiConfig.build(agent.parse_arguments([*_DEFAULT_ARGS, "--no-cache"]))
    org = MerakiOrganisation(
        config=config,
        client=MerakiClient(sdk, config),
        organisation=RawOrganizationFactory.build(id="123", name="Org-123", api={"enabled": True}),
    )
    before = int(time.time())

    list(org.query())

    after = time.time()
    [(t0, t1)] = windows
    start, end = (
        datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp() for t in (t0, t1)
    )
    assert end - start == 120
    assert before <= end <= after
