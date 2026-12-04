#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="misc"
# mypy: disable-error-code="no-untyped-def"
# mypy: disable-error-code="type-arg"

import io
import sys
from collections.abc import Callable, Container, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import NoReturn, override
from unittest.mock import MagicMock

import pytest

import cmk.ccc.debug
import cmk.ccc.resulttype as result
import cmk.plugins.collection.server_side_calls.ftp
import cmk.utils.password_store
from cmk.automations import results as automation_results
from cmk.automations.results import DiagHostResult
from cmk.base import config
from cmk.base.app import make_app
from cmk.base.automations import check_mk

# We need an active check plugin that exists.
# The ExecutableFinder demands a location that exits :-/
# We're importing it here, so that this fails the linters if that is removed.
from cmk.base.automations.automations import AutomationContext
from cmk.base.config import ConfigCache, ObjectAttributes
from cmk.ccc.hostaddress import HostAddress, HostName
from cmk.ccc.version import edition
from cmk.checkengine.discovery import CheckPreview, CheckPreviewEntry, QualifiedDiscovery
from cmk.checkengine.plugins import AgentBasedPlugins
from cmk.checkengine.submitters import ServiceDetails, ServiceState
from cmk.discover_plugins import PluginLocation
from cmk.fetchers import (
    Fetcher,
    FetcherSecrets,
    Mode,
    PiggybackFetcher,
    PlainFetcherTrigger,
)
from cmk.relay_protocols.tasks import AdHocActiveCheckTask, AdHocSiteStores
from cmk.server_side_calls.v1 import ActiveCheckCommand, ActiveCheckConfig, replace_macros
from cmk.server_side_calls_backend import load_active_checks
from cmk.snmplib import oids_to_walk, SNMPContextConfig
from cmk.utils import config_warnings, paths
from cmk.utils.password_store import pending_secrets_path_site
from cmk.utils.rulesets.ruleset_matcher import RuleSpec
from cmk.utils.tags import TagGroupID, TagID
from tests.testlib.unit.base_configuration_scenario import Scenario
from tests.unit.cmk.base.empty_config import EMPTY_CONFIG

_TEST_LOCATION = PluginLocation(
    cmk.plugins.collection.server_side_calls.ftp.__name__,
    "yolo",
)

# What the fake site holds as its pending trusted CAs (var/ssl/ca-certificates.crt).
_PENDING_CA_BUNDLE = "-----BEGIN CERTIFICATE-----\npending CA\n"

_HOST_ATTRS = {
    "alias": "my_host_alias",
    "_ADDRESS_4": "127.0.0.1",
    "address": "127.0.0.1",
    "_ADDRESS_FAMILY": "4",
    "display_name": "my_host",
}


@dataclass(frozen=True)
class _FakeServiceData:
    description: str
    command: tuple[str, ...]


def _prepare(
    monkeypatch: pytest.MonkeyPatch,
    *,
    relay_id: str | None,
    loaded_active_checks: Mapping[PluginLocation, ActiveCheckConfig],
    service_attrs: ObjectAttributes | None = None,
    relay_supported_active_checks: Container[str] = frozenset(),
) -> tuple[AutomationContext, ConfigCache, config.LoadingResult]:
    _patch_plugin_loading(monkeypatch, loaded_active_checks)
    monkeypatch.setattr(ConfigCache, "get_host_attributes", lambda *a, **kw: _HOST_ATTRS)
    monkeypatch.setattr(check_mk, "get_service_attributes", lambda *a, **kw: service_attrs or {})
    monkeypatch.setattr(config, config.load_resource_cfg_macros.__name__, lambda *a, **kw: {})
    monkeypatch.setattr(config, "get_relay_id", lambda *a, **kw: relay_id)
    paths.trusted_ca_file.parent.mkdir(parents=True, exist_ok=True)
    paths.trusted_ca_file.write_text(_PENDING_CA_BUNDLE)
    app = make_app(edition(paths.omd_root))
    config_cache = config.ConfigCache(
        EMPTY_CONFIG,
        app.get_builtin_host_labels,
        relay_supported_active_checks=relay_supported_active_checks,
    )
    context = AutomationContext(
        edition=app.edition,
        make_bake_on_restart=app.make_bake_on_restart,
        create_core=app.create_core,
        make_fetcher_trigger=app.make_fetcher_trigger,
        make_metric_backend_fetcher=app.make_metric_backend_fetcher,
        get_builtin_host_labels=app.get_builtin_host_labels,
    )
    loading_result = config.LoadingResult(
        loaded_config=EMPTY_CONFIG,
        config_cache=config_cache,
    )
    return context, config_cache, loading_result


class _MockFetcherTrigger(PlainFetcherTrigger):
    def __init__(self, payload: bytes, omd_root: Path) -> None:
        super().__init__(omd_root)
        self._payload = payload

    def _trigger(self, fetcher: Fetcher, mode: Mode, secret: FetcherSecrets) -> result.Result:
        if isinstance(fetcher, PiggybackFetcher):
            return result.OK(b"")
        return result.OK(self._payload)


class TestAutomationDiagHost:
    @pytest.fixture
    def hostname(self):
        return "testhost"

    @pytest.fixture
    def ipaddress(self):
        return "1.2.3.4"

    @pytest.fixture
    def raw_data(self):
        return "<<<check_mk>>>\nraw data"

    @pytest.fixture
    def scenario(self, hostname, ipaddress, monkeypatch):
        ts = Scenario()
        ts.add_host(hostname)
        ts.set_option("ipaddresses", {hostname: ipaddress})
        return ts.apply(monkeypatch)

    def test_execute(
        self, hostname: str, ipaddress: str, raw_data: str, scenario: ConfigCache
    ) -> None:
        args = [hostname, "agent", ipaddress, "", "6557", "10", "5", "5", ""]
        configured_tags = {
            HostName("testhost"): {
                TagGroupID("checkmk-agent"): TagID("checkmk-agent"),
                TagGroupID("piggyback"): TagID("auto-piggyback"),
                TagGroupID("networking"): TagID("lan"),
                TagGroupID("agent"): TagID("cmk-agent"),
                TagGroupID("criticality"): TagID("prod"),
                TagGroupID("snmp_ds"): TagID("no-snmp"),
                TagGroupID("site"): TagID("unit"),
                TagGroupID("address_family"): TagID("ip-v4-only"),
                TagGroupID("tcp"): TagID("tcp"),
                TagGroupID("ip-v4"): TagID("ip-v4"),
            }
        }

        loaded_config = replace(EMPTY_CONFIG, host_tags=configured_tags)

        assert check_mk.AutomationDiagHost().execute(
            AutomationContext(
                edition=(app := make_app(edition(paths.omd_root))).edition,
                make_bake_on_restart=app.make_bake_on_restart,
                create_core=app.create_core,
                make_fetcher_trigger=lambda *args: _MockFetcherTrigger(
                    raw_data.encode("utf-8"), Path("/")
                ),
                make_metric_backend_fetcher=app.make_metric_backend_fetcher,
                get_builtin_host_labels=app.get_builtin_host_labels,
            ),
            args,
            AgentBasedPlugins.empty(),
            config.LoadingResult(
                loaded_config=loaded_config,
                config_cache=ConfigCache(loaded_config, app.get_builtin_host_labels),
            ),
        ) == DiagHostResult(
            0,
            raw_data,
        )


MOCK_PLUGIN = ActiveCheckConfig(
    name="my_active_check",
    parameter_parser=lambda x: x,
    commands_function=lambda params, host_config: (
        ActiveCheckCommand(
            service_description=f"Active check of {host_config.name}",
            command_arguments=("--arg1", "arument1", "--host_alias", f"{host_config.alias}"),
        ),
    ),
)


def _patch_plugin_loading(
    monkeypatch: pytest.MonkeyPatch,
    loaded_active_checks: Mapping[PluginLocation, ActiveCheckConfig],
) -> None:
    monkeypatch.setattr(
        config,
        load_active_checks.__name__,
        lambda *a, **kw: loaded_active_checks,
    )


class AutomationActiveCheckTestable(check_mk.AutomationActiveCheck):
    def _execute_check_plugin(self, commandline: Sequence[str]) -> tuple[int, str]:
        return (0, f"Assume I ran {commandline!r}")


@pytest.mark.parametrize(
    "active_checks, loaded_active_checks, host_attrs, service_attrs, active_check_args, expected_result",
    [
        pytest.param(
            [
                ("my_active_check", [{"description": "My active check", "param1": "param1"}]),
            ],
            {
                _TEST_LOCATION: MOCK_PLUGIN,
            },
            {
                "alias": "my_host_alias",
                "_ADDRESS_4": "127.0.0.1",
                "address": "127.0.0.1",
                "_ADDRESS_FAMILY": "4",
                "display_name": "my_host",
            },
            {},
            ["my_host", "my_active_check", "Active check of my_host"],
            automation_results.ActiveCheckResult(
                state=0,
                output="Assume I ran 'check_my_active_check --arg1 arument1 --host_alias my_host'",
            ),
            id="active_check",
        ),
        pytest.param(
            [
                ("my_active_check", [{"description": "My active check", "param1": "param1"}]),
            ],
            {
                _TEST_LOCATION: MOCK_PLUGIN,
            },
            {
                "alias": "my_host_alias",
                "_ADDRESS_4": "127.0.0.1",
                "address": "127.0.0.1",
                "_ADDRESS_FAMILY": "4",
                "display_name": "my_host",
            },
            {},
            ["my_host", "my_active_check", "Some other item"],
            automation_results.ActiveCheckResult(
                state=None, output="Failed to compute check result"
            ),
            id="no_active_check",
        ),
        pytest.param(
            [
                ("my_active_check", [{"description": "My active check", "param1": "param1"}]),
            ],
            {
                _TEST_LOCATION: ActiveCheckConfig(
                    name="my_active_check",
                    parameter_parser=lambda x: x,
                    commands_function=lambda params, host_config: (
                        ActiveCheckCommand(
                            service_description=f"Active check of {host_config.name}",
                            command_arguments=(
                                replace_macros("$_SERVICEFOO$", host_config.macros),
                            ),
                        ),
                    ),
                ),
            },
            {
                "alias": "my_host_alias",
                "_ADDRESS_4": "127.0.0.1",
                "address": "127.0.0.1",
                "_ADDRESS_FAMILY": "4",
                "display_name": "my_host",
            },
            {"_FOO": "BAR"},
            ["my_host", "my_active_check", "Active check of my_host"],
            automation_results.ActiveCheckResult(
                state=0, output="Assume I ran \"check_my_active_check 'BAR'\""
            ),
            id="custom_service_attribute",
        ),
    ],
)
def test_automation_active_check(
    active_checks: tuple[str, Sequence[Mapping[str, str]]],
    loaded_active_checks: Mapping[PluginLocation, ActiveCheckConfig],
    host_attrs: Mapping[str, str],
    service_attrs: Mapping[str, str],
    active_check_args: list[str],
    expected_result: automation_results.ActiveCheckResult,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plugin_loading(monkeypatch, loaded_active_checks)
    monkeypatch.setattr(ConfigCache, "get_host_attributes", lambda *a, **kw: host_attrs)
    monkeypatch.setattr(check_mk, "get_service_attributes", lambda *a, **kw: service_attrs)
    monkeypatch.setattr(config, config.load_resource_cfg_macros.__name__, lambda *a, **kw: {})

    app = make_app(edition(paths.omd_root))
    config_cache = config.ConfigCache(EMPTY_CONFIG, app.get_builtin_host_labels)
    monkeypatch.setattr(config_cache, "active_checks", lambda *a, **kw: active_checks)

    active_check = AutomationActiveCheckTestable()
    assert (
        active_check.execute(
            AutomationContext(
                edition=app.edition,
                make_bake_on_restart=app.make_bake_on_restart,
                create_core=app.create_core,
                make_fetcher_trigger=app.make_fetcher_trigger,
                make_metric_backend_fetcher=app.make_metric_backend_fetcher,
                get_builtin_host_labels=app.get_builtin_host_labels,
            ),
            active_check_args,
            AgentBasedPlugins.empty(),
            config.LoadingResult(
                loaded_config=EMPTY_CONFIG,
                config_cache=config_cache,
            ),
        )
        == expected_result
    )


@pytest.mark.parametrize(
    "active_checks, loaded_active_checks, host_attrs, active_check_args, error_message",
    [
        pytest.param(
            [
                ("my_active_check", [{"description": "My active check", "param1": "param1"}]),
            ],
            {
                PluginLocation("some_module", "some_name"): ActiveCheckConfig(
                    name="my_active_check",
                    parameter_parser=lambda x: x,
                    commands_function=lambda params, host_config: (
                        ActiveCheckCommand(
                            service_description=f"Active check of {host_config.name}",
                            command_arguments=(1, 2, 3),  # type: ignore[arg-type]  # wrong on purpose
                        ),
                    ),
                ),
            },
            {
                "alias": "my_host_alias",
                "_ADDRESS_4": "127.0.0.1",
                "address": "127.0.0.1",
                "_ADDRESS_FAMILY": "4",
                "display_name": "my_host",
            },
            ["my_host", "my_active_check", "Active check of my_host"],
            (
                "\nWARNING: Config creation for active check my_active_check failed on my_host: "
                "Got invalid argument list from SSC plugin: 1 at index 0 in (1, 2, 3). Expected either `str` or `Secret`.\n"
            ),
            id="invalid_args",
        ),
    ],
)
def test_automation_active_check_invalid_args(
    active_checks: tuple[str, Sequence[Mapping[str, str]]],
    loaded_active_checks: Mapping[PluginLocation, ActiveCheckConfig],
    host_attrs: Mapping[str, str],
    active_check_args: list[str],
    error_message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_plugin_loading(monkeypatch, loaded_active_checks)
    monkeypatch.setattr(ConfigCache, "get_host_attributes", lambda *a, **kw: host_attrs)
    monkeypatch.setattr(config, config.load_resource_cfg_macros.__name__, lambda *a, **kw: {})

    loaded_config = replace(
        EMPTY_CONFIG, ipaddresses={HostName("my_host"): HostAddress("127.0.0.1")}
    )
    app = make_app(edition(paths.omd_root))
    config_cache = config.ConfigCache(loaded_config, app.get_builtin_host_labels)
    monkeypatch.setattr(config_cache, "active_checks", lambda *a, **kw: active_checks)

    monkeypatch.setattr(cmk.ccc.debug, "enabled", lambda: False)

    active_check = check_mk.AutomationActiveCheck()
    active_check.execute(
        AutomationContext(
            edition=app.edition,
            make_bake_on_restart=app.make_bake_on_restart,
            create_core=app.create_core,
            make_fetcher_trigger=app.make_fetcher_trigger,
            make_metric_backend_fetcher=app.make_metric_backend_fetcher,
            get_builtin_host_labels=app.get_builtin_host_labels,
        ),
        active_check_args,
        AgentBasedPlugins.empty(),
        config.LoadingResult(loaded_config=loaded_config, config_cache=config_cache),
    )

    assert error_message == capsys.readouterr().err


class _RecordingAutomation(check_mk.AutomationActiveCheck):
    def __init__(self) -> None:
        self.calls: dict[str, str | tuple[str, str, str]] = {}
        self.shipped_site_stores: AdHocSiteStores | None = None

    @override
    def _execute_check_plugin(self, commandline: str) -> tuple[ServiceState, ServiceDetails]:
        self.calls["local"] = commandline
        return (0, "local output")

    @override
    def _execute_check_plugin_on_relay(
        self,
        relay_id: str,
        host: HostName,
        command_line: str,
        *,
        site_stores: AdHocSiteStores | None = None,
    ) -> tuple[ServiceState, ServiceDetails]:
        self.calls["relay"] = (relay_id, str(host), command_line)
        self.shipped_site_stores = site_stores
        return (0, "relay output")


def test_active_check_on_relay_host_routes_to_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    app, config_cache, lr = _prepare(monkeypatch, relay_id="relay-1", loaded_active_checks={})
    monkeypatch.setattr(
        config_cache,
        "active_check_services",
        lambda *a, **kw: iter([_FakeServiceData("My svc", ("check_httpv2", "-u", "http://x"))]),
    )
    auto = _RecordingAutomation()
    result = auto.execute(
        app, ["my_host", "my_active_check", "My svc"], AgentBasedPlugins.empty(), lr
    )
    assert result == automation_results.ActiveCheckResult(state=0, output="relay output")
    assert auto.calls["relay"] == ("relay-1", "my_host", "check_httpv2 -u http://x")
    assert "local" not in auto.calls


def test_active_check_on_non_relay_host_runs_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    app, config_cache, lr = _prepare(monkeypatch, relay_id=None, loaded_active_checks={})
    monkeypatch.setattr(
        config_cache,
        "active_check_services",
        lambda *a, **kw: iter([_FakeServiceData("My svc", ("check_httpv2", "-u", "http://x"))]),
    )
    auto = _RecordingAutomation()
    result = auto.execute(
        app, ["my_host", "my_active_check", "My svc"], AgentBasedPlugins.empty(), lr
    )
    assert result == automation_results.ActiveCheckResult(state=0, output="local output")
    assert auto.calls["local"] == "check_httpv2 -u http://x"
    assert "relay" not in auto.calls


def test_active_check_site_side_only_on_relay_host_runs_locally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # cmk_inv is site-side-only: even on a relay host it must run on the site, not the relay.
    app, config_cache, lr = _prepare(monkeypatch, relay_id="relay-1", loaded_active_checks={})
    monkeypatch.setattr(
        config_cache,
        "active_check_services",
        lambda *a, **kw: iter(
            [_FakeServiceData("Check_MK HW/SW Inventory", ("check_cmk_inv", "--inv"))]
        ),
    )
    auto = _RecordingAutomation()
    result = auto.execute(
        app,
        ["my_host", "cmk_inv", "Check_MK HW/SW Inventory"],
        AgentBasedPlugins.empty(),
        lr,
    )
    assert result == automation_results.ActiveCheckResult(state=0, output="local output")
    assert auto.calls["local"] == "check_cmk_inv --inv"
    assert "relay" not in auto.calls


def test_active_check_unsupported_on_relay_reports_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    context, config_cache, lr = _prepare(
        monkeypatch, relay_id="relay-1", loaded_active_checks={_TEST_LOCATION: MOCK_PLUGIN}
    )
    monkeypatch.setattr(
        config_cache,
        "active_checks",
        lambda *a, **kw: [
            ("my_active_check", [{"description": "My active check", "param1": "param1"}])
        ],
    )
    result = AutomationActiveCheckTestable().execute(
        context,
        ["my_host", "my_active_check", "Active check of my_host"],
        AgentBasedPlugins.empty(),
        lr,
    )
    assert result == automation_results.ActiveCheckResult(
        state=3, output="UNKNOWN - Active check 'my_active_check' is not supported on relays"
    )


def _plugin_passing_a_password(name: str) -> ActiveCheckConfig:
    return ActiveCheckConfig(
        name=name,
        parameter_parser=lambda params: params,
        commands_function=lambda params, host_config: (
            ActiveCheckCommand(
                service_description="Password check",
                command_arguments=("--password-id", params["password"]),
            ),
        ),
    )


def _password_check_on(
    monkeypatch: pytest.MonkeyPatch, *, relay_id: str | None, plugin: str
) -> _RecordingAutomation:
    """Run the automation for a check whose rule holds an explicit password."""
    context, config_cache, lr = _prepare(
        monkeypatch,
        relay_id=relay_id,
        loaded_active_checks={_TEST_LOCATION: _plugin_passing_a_password(plugin)},
        relay_supported_active_checks=frozenset({"httpv2"}),
    )
    password = ("cmk_postprocessed", "explicit_password", ("uuid1234", "s3cret"))
    monkeypatch.setattr(
        config_cache,
        "active_checks",
        lambda *a, **kw: [(plugin, [{"description": "Password check", "password": password}])],
    )
    # Setup keeps the rule's explicit password in the site's pending store.
    monkeypatch.setenv(
        "PASSWORD_STORE_SECRET_FILE", str(paths.omd_root / "etc/password_store.secret")
    )
    cmk.utils.password_store.save({"uuid1234": "s3cret"}, pending_secrets_path_site())
    automation = _RecordingAutomation()
    automation.execute(
        context, ["my_host", plugin, "Password check"], AgentBasedPlugins.empty(), lr
    )
    return automation


def test_discovery_page_run_on_a_relay_ships_the_pending_passwords_and_cas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The relay gets the pending stores inline; the command refers to a per-run store.

    The relay has neither the site's pending password file nor its pending CA bundle,
    so the task carries both, and the password reference names the store the relay
    will write for this run below its tmp directory, as an ad-hoc fetch does.
    """
    automation = _password_check_on(monkeypatch, relay_id="relay-1", plugin="httpv2")

    relay_call = automation.calls["relay"]
    assert isinstance(relay_call, tuple)
    relay_id, _host, command = relay_call
    assert relay_id == "relay-1"
    assert automation.shipped_site_stores is not None
    assert automation.shipped_site_stores.passwords is not None
    store = automation.shipped_site_stores.passwords.path
    assert store.startswith(str(paths.relative_tmp_dir / "passwords_adhoc_")), store
    assert command == f"check_httpv2 --password-id uuid1234:{store}"
    assert automation.shipped_site_stores.passwords.values == {"uuid1234": "s3cret"}
    assert automation.shipped_site_stores.ca_bundle == _PENDING_CA_BUNDLE


def test_discovery_page_run_on_the_site_keeps_the_sites_pending_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A check the site runs itself refers to the site's merged store and ships nothing."""
    automation = _password_check_on(monkeypatch, relay_id=None, plugin="httpv2")

    assert "relay" not in automation.calls
    assert automation.calls["local"] == (
        f"check_httpv2 --password-id uuid1234:{pending_secrets_path_site()}"
    )


def test_discovery_page_run_of_cmk_inv_on_a_relay_host_stays_on_the_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HW/SW Inventory runs on the site even for a relay host: no task, the site's store."""
    automation = _password_check_on(monkeypatch, relay_id="relay-1", plugin="cmk_inv")

    assert "relay" not in automation.calls
    assert automation.calls["local"] == (
        f"check_cmk_inv --password-id uuid1234:{pending_secrets_path_site()}"
    )


def test_execute_on_relay_import_error_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    auto = check_mk.AutomationActiveCheck()

    def _raise(relay_id: str, host: HostName, command: str, **_kw: object) -> NoReturn:
        raise ImportError("enterprise package missing")

    monkeypatch.setattr(auto, "_submit_to_relay", _raise)
    state, output = auto._execute_check_plugin_on_relay(
        "relay-1", HostName("myhost"), "check_httpv2 -u http://x"
    )
    assert state == 3
    assert "not available" in output


def test_execute_on_relay_submit_failure_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    auto = check_mk.AutomationActiveCheck()
    monkeypatch.setattr(cmk.ccc.debug, "enabled", lambda: False)

    def _raise(relay_id: str, host: HostName, command: str, **_kw: object) -> NoReturn:
        raise TimeoutError("no result")

    monkeypatch.setattr(auto, "_submit_to_relay", _raise)
    state, output = auto._execute_check_plugin_on_relay(
        "relay-1", HostName("myhost"), "check_httpv2 -u http://x"
    )
    assert state == 3
    assert "relay execution failed" in output


def test_relay_wait_timeout_outlasts_the_relays_own_timeout() -> None:
    """The site must outlive the relay's own execution budget.

    The task timeout is the relay's, and its clock only starts once the relay
    dequeues the task; the site's wait starts at submit. Waiting exactly as long
    means the site always gives up first, so the relay's timeout result - the one
    naming the reason - could never be read.
    """
    task = AdHocActiveCheckTask(host="myhost", command="check_httpv2 -u http://x")
    assert check_mk._relay_wait_timeout(task) > task.timeout


@pytest.mark.parametrize(
    "contexts",
    [
        pytest.param([""], id="single_default_context"),
        pytest.param(["", "vrf1", "mgmt"], id="multiple_contexts"),
    ],
)
def test_execute_snmp_walk_uses_all_configured_contexts(contexts: list[str]) -> None:
    """All configured SNMPv3 contexts are used when downloading an SNMP walk."""
    snmp_config_mock = MagicMock()
    snmp_config_mock.snmpv3_contexts_of.return_value = SNMPContextConfig(
        section=None, contexts=contexts, timeout_policy="stop"
    )
    backend_mock = MagicMock()
    backend_mock.walk.return_value = []

    check_mk._execute_snmp_walk(snmp_config_mock, backend_mock)

    walked_contexts = [c.kwargs["context"] for c in backend_mock.walk.call_args_list]
    assert walked_contexts == contexts * len(oids_to_walk())


def test_execute_snmp_walk_deduplicates_oids_across_contexts() -> None:
    """OIDs returned by multiple contexts for the same walk OID appear only once in the output."""
    shared_oid = ".1.3.6.1.2.1.1.0"
    snmp_config_mock = MagicMock()
    snmp_config_mock.snmpv3_contexts_of.return_value = SNMPContextConfig(
        section=None, contexts=["", "vrf1"], timeout_policy="stop"
    )
    backend_mock = MagicMock()
    # Return the shared OID only when walking the first subtree, empty for others.
    backend_mock.walk.side_effect = lambda oid, context: (
        [(shared_oid, b"value")] if oid == ".1.3.6.1.2.1" else []
    )

    raw_data, _ = check_mk._execute_snmp_walk(snmp_config_mock, backend_mock)

    assert raw_data.count(shared_oid.encode()) == 1
    assert b".1.3.6.1.2.1.1.0 value" in raw_data


class TestWarnServiceNameConflicts:
    """Unit tests for _warn_service_name_conflicts."""

    def _make_entry(
        self,
        description: str,
        check_plugin_name: str,
        check_source: str = "unchanged",
        item: str | None = None,
    ) -> CheckPreviewEntry:
        return CheckPreviewEntry(
            check_source=check_source,
            check_plugin_name=check_plugin_name,
            ruleset_name=None,
            discovery_ruleset_name=None,
            item=item,
            old_discovered_parameters={},
            new_discovered_parameters={},
            effective_parameters={},
            description=description,
            state=None,
            output="",
            metrics=[],
            old_labels={},
            new_labels={},
            found_on_nodes=[HostName("my_host")],
        )

    def _make_preview(self, entries: list) -> CheckPreview:
        return CheckPreview(
            table={HostName("my_host"): entries},
            labels=QualifiedDiscovery.empty(),
            source_results={},
            kept_labels={},
        )

    def test_no_conflict(self) -> None:
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Service A", "plugin_one", "unchanged"),
                self._make_entry("Service B", "plugin_two", "new"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        assert config_warnings.get_configuration(additional_warnings=()) == []

    def test_passive_passive_conflict_emits_warning(self) -> None:
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Check_MK Agent", "checkmk_agent", "unchanged"),
                self._make_entry("Check_MK Agent", "custom_query_metric_backend", "new"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        warnings = config_warnings.get_configuration(additional_warnings=())
        assert len(warnings) == 1
        assert "Check_MK Agent" in warnings[0]
        assert "checkmk_agent" in warnings[0]
        assert "custom_query_metric_backend" in warnings[0]

    def test_vanished_monitored_conflict_emits_warning(self) -> None:
        """A vanished (but still monitored) service can conflict with a new service.

        This is the real-world scenario: the existing monitored service shows as
        "vanished" on the discovery page while the new conflicting service is "new".
        """
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Check_MK Agent", "checkmk_agent", "vanished"),
                self._make_entry("Check_MK Agent", "custom_query_metric_backend", "new"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        warnings = config_warnings.get_configuration(additional_warnings=())
        assert len(warnings) == 1
        assert "Check_MK Agent" in warnings[0]
        assert "checkmk_agent" in warnings[0]
        assert "custom_query_metric_backend" in warnings[0]

    def test_more_than_two_conflicts_emits_single_warning(self) -> None:
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("My Service", "plugin_a", "unchanged"),
                self._make_entry("My Service", "plugin_b", "new"),
                self._make_entry("My Service", "plugin_c", "new"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        warnings = config_warnings.get_configuration(additional_warnings=())
        assert len(warnings) == 1
        assert "My Service" in warnings[0]
        assert "plugin_a" in warnings[0]
        assert "plugin_b" in warnings[0]
        assert "plugin_c" in warnings[0]

    def test_ignored_active_does_not_trigger_warning(self) -> None:
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Service A", "plugin_one", "ignored_active"),
                self._make_entry("Service A", "plugin_two", "unchanged"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        assert config_warnings.get_configuration(additional_warnings=()) == []

    def test_active_passive_conflict_emits_warning(self) -> None:
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Check_MK Agent", "checkmk_agent", "unchanged"),
                self._make_entry("Check_MK Agent", "httpv2", "active"),
            ]
        )
        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)
        warnings = config_warnings.get_configuration(additional_warnings=())
        assert len(warnings) == 1
        assert "Check_MK Agent" in warnings[0]

    def test_warning_is_plain_text(self) -> None:
        """The warning goes to the console as well as to the GUI, which escapes it (CMK-43495)."""
        config_warnings.initialize()
        preview = self._make_preview(
            [
                self._make_entry("Disk", "local", "new", item="Disk"),
                self._make_entry("Disk", "mrpe", "new", item="Disk"),
            ]
        )

        check_mk._warn_service_name_conflicts(HostName("my_host"), preview)

        assert config_warnings.get_configuration(additional_warnings=()) == [
            (
                "Duplicate service name 'Disk' for host 'my_host'. Only one of the following"
                " services can be monitored at a time: local (item: 'Disk'), mrpe (item: 'Disk')."
            )
        ]


_FOREIGN_REPLIES_ONLY = """\
PING 10.255.255.1 (10.255.255.1) 56(84) bytes of data.
64 bytes from 127.0.0.1: icmp_seq=1 ttl=64 time=0.032 ms (DIFFERENT ADDRESS!)
64 bytes from 127.0.0.1: icmp_seq=2 ttl=64 time=0.033 ms (DIFFERENT ADDRESS!)

--- 10.255.255.1 ping statistics ---
1 packets transmitted, 2 received, -100% packet loss, time 0ms
rtt min/avg/max/mdev = 0.032/0.032/0.033/0.000 ms
"""


def _ping_printing(*outputs: str) -> Callable[[Sequence[str]], CompletedProcess[str]]:
    remaining = iter(outputs)

    def run_ping(command: Sequence[str]) -> CompletedProcess[str]:
        return CompletedProcess(command, 0, stdout=next(remaining))

    return run_ping


def test_ping_answered_only_by_another_host_fails() -> None:
    status, _output = check_mk.ping_target(
        ["ping"], "10.255.255.1", _ping_printing(_FOREIGN_REPLIES_ONLY, _FOREIGN_REPLIES_ONLY)
    )

    assert status == 1


def test_ping_answered_by_the_target_after_a_run_with_only_foreign_replies_succeeds() -> None:
    target_answers = """\
PING 10.255.255.1 (10.255.255.1) 56(84) bytes of data.
64 bytes from 10.255.255.1: icmp_seq=1 ttl=64 time=0.031 ms
64 bytes from 10.255.255.1: icmp_seq=2 ttl=64 time=0.029 ms

--- 10.255.255.1 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 201ms
rtt min/avg/max/mdev = 0.029/0.030/0.031/0.001 ms
"""

    status, _output = check_mk.ping_target(
        ["ping"], "10.255.255.1", _ping_printing(_FOREIGN_REPLIES_ONLY, target_answers)
    )

    assert status == 0


def test_ping_answered_by_the_target_among_foreign_replies_succeeds() -> None:
    output = """\
PING 127.0.0.2 (127.0.0.2) 56(84) bytes of data.
64 bytes from 127.0.0.1: icmp_seq=1 ttl=64 time=0.029 ms (DIFFERENT ADDRESS!)
64 bytes from 127.0.0.2: icmp_seq=1 ttl=64 time=0.031 ms (DUP!)
64 bytes from 127.0.0.1: icmp_seq=2 ttl=64 time=0.031 ms (DIFFERENT ADDRESS!)

--- 127.0.0.2 ping statistics ---
1 packets transmitted, 2 received, +1 duplicates, -100% packet loss, time 0ms
rtt min/avg/max/mdev = 0.029/0.030/0.031/0.000 ms
"""

    status, _output = check_mk.ping_target(["ping"], "127.0.0.2", _ping_printing(output))

    assert status == 0


def test_ping_succeeds_with_the_old_iputils_ipv6_header() -> None:
    output = """\
PING ::1(::1) 56 data bytes
64 bytes from ::1: icmp_seq=1 ttl=64 time=0.040 ms
64 bytes from ::1: icmp_seq=2 ttl=64 time=0.035 ms

--- ::1 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 1001ms
rtt min/avg/max/mdev = 0.035/0.037/0.040/0.002 ms
"""

    status, _output = check_mk.ping_target(["ping6"], "::1", _ping_printing(output))

    assert status == 0


def _analyze_host_rulesets(
    monkeypatch: pytest.MonkeyPatch,
    config_cache: ConfigCache,
    host_name: str,
    rulesets: Mapping[str, Sequence[RuleSpec[int]]],
) -> automation_results.AnalyzeHostRulesetsResult:
    context, _config_cache, _loading_result = _prepare(
        monkeypatch, relay_id=None, loaded_active_checks={}
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(repr(rulesets)))
    return check_mk.automation_analyze_host_rulesets(
        context,
        [host_name],
        None,
        config.LoadingResult(loaded_config=config_cache._loaded_config, config_cache=config_cache),
    )


def _analyze_host_rulesets_ineffective_rules(
    monkeypatch: pytest.MonkeyPatch,
    config_cache: ConfigCache,
    host_names: Sequence[str] | None,
    rulesets: Mapping[str, Sequence[RuleSpec[int]]],
) -> automation_results.AnalyzeHostRulesetsIneffectiveRulesResult:
    context, _config_cache, _loading_result = _prepare(
        monkeypatch, relay_id=None, loaded_active_checks={}
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(repr((host_names, rulesets))))
    return check_mk.automation_analyze_host_rulesets_ineffective_rules(
        context,
        [],
        None,
        config.LoadingResult(loaded_config=config_cache._loaded_config, config_cache=config_cache),
    )


def test_analyze_host_rulesets_reports_the_matching_rules_per_ruleset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = Scenario()
    ts.add_host(HostName("test-host"), tags={TagGroupID("criticality"): TagID("test")})
    config_cache = ts.apply(monkeypatch)
    rulesets: dict[str, list[RuleSpec[int]]] = {
        "unconditional": [{"id": "01", "value": 1, "condition": {}}],
        "tagged": [
            {
                "id": "02",
                "value": 2,
                "condition": {"host_tags": {TagGroupID("criticality"): TagID("prod")}},
            },
            {
                "id": "03",
                "value": 3,
                "condition": {"host_tags": {TagGroupID("criticality"): TagID("test")}},
            },
        ],
    }

    result = _analyze_host_rulesets(monkeypatch, config_cache, "test-host", rulesets)

    assert result == automation_results.AnalyzeHostRulesetsResult(
        {"unconditional": ["01"], "tagged": ["03"]}
    )


def test_analyze_host_rulesets_matches_nothing_for_an_unknown_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = Scenario()
    ts.add_host(HostName("test-host"))
    config_cache = ts.apply(monkeypatch)
    rulesets: dict[str, list[RuleSpec[int]]] = {
        "unconditional": [{"id": "01", "value": 1, "condition": {}}],
    }

    result = _analyze_host_rulesets(monkeypatch, config_cache, "unknown-host", rulesets)

    assert result == automation_results.AnalyzeHostRulesetsResult({"unconditional": []})


def test_host_rulesets_ineffective_rules_reports_the_rules_matching_no_host_per_ruleset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = Scenario()
    ts.add_host(HostName("test-host"), tags={TagGroupID("criticality"): TagID("test")})
    config_cache = ts.apply(monkeypatch)
    rulesets: dict[str, list[RuleSpec[int]]] = {
        "unconditional": [{"id": "01", "value": 1, "condition": {}}],
        "tagged": [
            {
                "id": "02",
                "value": 2,
                "condition": {"host_tags": {TagGroupID("criticality"): TagID("prod")}},
            },
            {
                "id": "03",
                "value": 3,
                "condition": {"host_tags": {TagGroupID("criticality"): TagID("test")}},
            },
        ],
    }

    result = _analyze_host_rulesets_ineffective_rules(monkeypatch, config_cache, None, rulesets)

    assert result == automation_results.AnalyzeHostRulesetsIneffectiveRulesResult(
        {"unconditional": [], "tagged": ["02"]}
    )


def test_host_rulesets_ineffective_rules_takes_offline_hosts_into_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = Scenario()
    ts.add_host(HostName("online-host"))
    ts.add_host(HostName("offline-host"), tags={TagGroupID("criticality"): TagID("offline")})
    ts.set_option(
        "only_hosts",
        [
            {
                "id": "only",
                "value": True,
                "condition": {"host_tags": {TagGroupID("criticality"): {"$ne": TagID("offline")}}},
            }
        ],
    )
    config_cache = ts.apply(monkeypatch)
    assert config_cache.is_offline(HostName("offline-host"))
    rulesets: dict[str, list[RuleSpec[int]]] = {
        "online": [{"id": "01", "value": 1, "condition": {"host_name": ["online-host"]}}],
        "offline": [{"id": "02", "value": 2, "condition": {"host_name": ["offline-host"]}}],
        "unknown": [{"id": "03", "value": 3, "condition": {"host_name": ["unknown-host"]}}],
    }

    result = _analyze_host_rulesets_ineffective_rules(monkeypatch, config_cache, None, rulesets)

    assert result == automation_results.AnalyzeHostRulesetsIneffectiveRulesResult(
        {"online": [], "offline": [], "unknown": ["03"]}
    )


def test_host_rulesets_ineffective_rules_matches_the_given_hosts_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = Scenario()
    ts.add_host(HostName("asked-host"))
    ts.add_host(HostName("other-host"))
    config_cache = ts.apply(monkeypatch)
    rulesets: dict[str, list[RuleSpec[int]]] = {
        "asked": [{"id": "01", "value": 1, "condition": {"host_name": ["asked-host"]}}],
        "other": [{"id": "02", "value": 2, "condition": {"host_name": ["other-host"]}}],
    }

    result = _analyze_host_rulesets_ineffective_rules(
        monkeypatch, config_cache, ["asked-host"], rulesets
    )

    assert result == automation_results.AnalyzeHostRulesetsIneffectiveRulesResult(
        {"asked": [], "other": ["02"]}
    )
