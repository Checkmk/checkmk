#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from cmk.ccc.site import SiteId
from cmk.ccc.version import Edition
from cmk.gui.exceptions import MKUserError
from cmk.gui.form_specs import get_visitor, RawDiskData, RawFrontendData, VisitorOptions
from cmk.gui.form_specs._utils import migrate_form_spec_disk_value
from cmk.gui.wato._check_mk_configuration import (
    _migrate_log_levels,
    _migrate_piggybacked_host_files,
    _trusted_cas_form,
    AgentConfigOnlyFrom,
    AgentEncryption,
    AgentPorts,
    CheckMkExitStatus,
    ConfigVariableChooseSNMPBackend,
    ConfigVariableTableRowLimit,
    ConfigVariableTrustedCertificateAuthorities,
    make_snmp_backend_hosts_rulespec,
    PeriodicDiscovery,
    Snmpv3Contexts,
)
from cmk.gui.watolib.config_domain_name import GlobalSettingsContext
from cmk.gui.watolib.config_domains import ConfigDomainCACertificates, ConfigDomainCore
from cmk.livestatus_client import SiteConfigurations
from cmk.rulesets.v1.form_specs import DefaultValue, FormSpec, Integer


@pytest.mark.parametrize(
    ("rule_value", "expected_result"),
    [
        pytest.param(
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "max_cache_age": "global",
                        "piggybacked_hostname_conditions": [
                            ("exact_match", "some-host"),
                            ("regular_expression", "test.*"),
                        ],
                        "validity": {"check_mk_state": 0, "period": 60},
                    },
                ],
            },
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "max_cache_age": "global",
                        "piggybacked_hostname_conditions": [
                            ("exact_match", "some-host"),
                            ("regular_expression", "test.*"),
                        ],
                        "validity": {"check_mk_state": 0, "period": 60},
                    },
                ],
            },
            id="up-to-date format",
        ),
        pytest.param(
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "piggybacked_hostname_expressions": ["valid"],
                        "max_cache_age": "global",
                        "validity": {"period": 60, "check_mk_state": 0},
                    },
                ],
            },
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "max_cache_age": "global",
                        "piggybacked_hostname_conditions": [("exact_match", "valid")],
                        "validity": {"check_mk_state": 0, "period": 60},
                    },
                ],
            },
            id="legacy format with valid host name",
        ),
        pytest.param(
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "piggybacked_hostname_expressions": ["~test.*"],
                        "max_cache_age": "global",
                        "validity": {"period": 60, "check_mk_state": 0},
                    },
                ],
            },
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "max_cache_age": "global",
                        "piggybacked_hostname_conditions": [("regular_expression", "test.*")],
                        "validity": {"check_mk_state": 0, "period": 60},
                    },
                ],
            },
            id="legacy format with regular expression",
        ),
        pytest.param(
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [
                    {
                        "piggybacked_hostname_expressions": ["^test$", "^test2.*"],
                        "max_cache_age": "global",
                        "validity": {"period": 60, "check_mk_state": 0},
                    }
                ],
            },
            {
                "global_max_cache_age": "global",
                "global_validity": {"period": 60, "check_mk_state": 0},
                "per_piggybacked_host": [],
            },
            id="legacy format with invalid host names",
        ),
    ],
)
def test_migrate_piggybacked_host_files(
    rule_value: Mapping[str, object],
    expected_result: Mapping[str, object],
) -> None:
    assert _migrate_piggybacked_host_files(rule_value) == expected_result


@pytest.mark.parametrize(
    ("params", "expected_result"),
    [
        pytest.param(
            {"cmk.web": 30, "cmk.web.automations": 10},
            {"cmk.web": 30, "cmk.automations": 10},
            id="CMK-36979: rename carries the configured level over",
        ),
        pytest.param(
            # An already-migrated value wins; the stale key is dropped.
            {"cmk.automations": 10, "cmk.web.automations": 20},
            {"cmk.automations": 10},
            id="CMK-36979: existing new key is not clobbered",
        ),
        pytest.param(
            {"cmk.web": 30, "cmk.automations": 10},
            {"cmk.web": 30, "cmk.automations": 10},
            id="already migrated is unchanged",
        ),
    ],
)
def test_migrate_log_levels(
    params: dict[str, int],
    expected_result: dict[str, int],
) -> None:
    assert _migrate_log_levels(params) == expected_result


def _global_settings_context(
    edition: Edition, *, edits_site_specific_value: bool | None = None
) -> GlobalSettingsContext:
    return GlobalSettingsContext(
        target_site_id=SiteId("mysite"),
        edition_of_local_site=edition,
        site_neutral_log_dir=Path("/omd/sites/mysite/var/log"),
        site_neutral_var_dir=Path("/omd/sites/mysite/var"),
        configured_sites=SiteConfigurations({}),
        configured_graph_timeranges=[],
        folder_choices=lambda: [("", "Main")],
        edits_site_specific_value=edits_site_specific_value,
    )


def _validate_snmp_backend_default(edition: Edition, backend: str) -> Sequence[object]:
    """Validate a value of the global setting as if it came from the config file"""
    value_model = ConfigVariableChooseSNMPBackend.value_model(_global_settings_context(edition))
    assert isinstance(value_model, FormSpec)
    return get_visitor(
        value_model, VisitorOptions(migrate_values=True, mask_values=False)
    ).validate(RawDiskData(backend))


@pytest.mark.parametrize("backend", ["classic", "inline"])
def test_snmp_backend_available_in_pro(backend: str) -> None:
    assert not _validate_snmp_backend_default(Edition.PRO, backend)
    make_snmp_backend_hosts_rulespec(Edition.PRO).valuespec.validate_value(backend, "varprefix")


def test_classic_snmp_backend_available_in_community() -> None:
    assert not _validate_snmp_backend_default(Edition.COMMUNITY, "classic")
    make_snmp_backend_hosts_rulespec(Edition.COMMUNITY).valuespec.validate_value(
        "classic", "varprefix"
    )


def test_inline_snmp_backend_unavailable_in_community() -> None:
    """A value left over from a downgrade must be rejected, not silently accepted"""
    assert _validate_snmp_backend_default(Edition.COMMUNITY, "inline")
    with pytest.raises(MKUserError):
        make_snmp_backend_hosts_rulespec(Edition.COMMUNITY).valuespec.validate_value(
            "inline", "varprefix"
        )


def _table_row_limit_form_spec() -> Integer:
    form_spec = ConfigVariableTableRowLimit.value_model(_global_settings_context(Edition.COMMUNITY))
    assert isinstance(form_spec, Integer)
    return form_spec


def test_table_row_limit_uses_form_spec_backend() -> None:
    assert isinstance(
        ConfigVariableTableRowLimit.value_model(_global_settings_context(Edition.COMMUNITY)),
        FormSpec,
    )


def test_table_row_limit_default_matches_general_config() -> None:
    assert _table_row_limit_form_spec().prefill == DefaultValue(100)


def test_table_row_limit_valid_value_round_trips_as_int() -> None:
    visitor = get_visitor(
        _table_row_limit_form_spec(),
        VisitorOptions(migrate_values=False, mask_values=False),
    )
    assert visitor.validate(RawFrontendData(50)) == []
    assert visitor.to_disk(RawFrontendData(50)) == 50


def test_table_row_limit_rejects_value_below_minimum() -> None:
    visitor = get_visitor(
        _table_row_limit_form_spec(),
        VisitorOptions(migrate_values=False, mask_values=False),
    )
    assert visitor.validate(RawFrontendData(0))


def test_table_row_limit_upgrade_keeps_stored_int() -> None:
    assert migrate_form_spec_disk_value(_table_row_limit_form_spec(), 42) == 42


@pytest.mark.parametrize(
    ("contexts", "expected_form_value"),
    [
        pytest.param(["vrf1", "mgmt"], [False, ["vrf1", "mgmt"]], id="without default context"),
        pytest.param(["vrf1", "", "mgmt"], [True, ["vrf1", "mgmt"]], id="with default context"),
    ],
)
def test_snmpv3_contexts_rule_maps_the_default_context_to_the_checkbox(
    contexts: list[str], expected_form_value: list[object]
) -> None:
    form_value = Snmpv3Contexts.valuespec.value_to_json((None, contexts, "stop_on_timeout"))

    assert form_value == [None, expected_form_value, "stop_on_timeout"]


def test_snmpv3_contexts_rule_keeps_existing_rules_without_default_context() -> None:
    rule_value = (None, ["vrf1", "mgmt"], "stop_on_timeout")

    assert Snmpv3Contexts.valuespec.transform_value(rule_value) == rule_value


def test_snmpv3_contexts_rule_moves_the_default_context_first() -> None:
    rule_value = Snmpv3Contexts.valuespec.transform_value(
        (None, ["vrf1", "", "mgmt"], "stop_on_timeout")
    )

    assert rule_value == (None, ["", "vrf1", "mgmt"], "stop_on_timeout")


def test_trusted_cas_change_activates_the_core() -> None:
    """The core snapshots the trusted CA bundle into every helper config serial, and relays
    receive that serial. Without a core activation a new CA never reaches them."""
    domain_idents = [d.ident() for d in ConfigVariableTrustedCertificateAuthorities.all_domains()]
    assert domain_idents[0] == ConfigDomainCACertificates.ident()
    assert ConfigDomainCore.ident() in domain_idents


def _trusted_cas_form_spec(
    central_cas: Sequence[str], *, edits_site_specific_value: bool
) -> FormSpec[object]:
    return _trusted_cas_form(
        _global_settings_context(
            Edition.COMMUNITY, edits_site_specific_value=edits_site_specific_value
        ),
        lambda: central_cas,
    )


def _shown_trusted_cas(
    central_cas: Sequence[str], disk_value: object, *, edits_site_specific_value: bool
) -> object:
    _spec, value = get_visitor(
        _trusted_cas_form_spec(central_cas, edits_site_specific_value=edits_site_specific_value),
        VisitorOptions(migrate_values=False, mask_values=False),
    ).to_vue(RawDiskData(disk_value))
    return value


@pytest.mark.usefixtures("request_context")
def test_a_site_shows_each_central_ca_as_trusted_or_not() -> None:
    value = _shown_trusted_cas(
        ["central A", "central B"],
        {"use_system_wide_cas": True, "trusted_cas": ["own", "central B"]},
        edits_site_specific_value=True,
    )
    assert value == {
        "use_system_wide_cas": True,
        "inherited": ["central B"],
        "trusted_cas": ["own"],
    }


def test_a_site_stores_the_trusted_central_cas_before_its_own() -> None:
    disk_value = get_visitor(
        _trusted_cas_form_spec(["central A", "central B"], edits_site_specific_value=True),
        VisitorOptions(migrate_values=False, mask_values=False),
    ).to_disk(
        RawFrontendData(
            {
                "use_system_wide_cas": False,
                "inherited": ["central B"],
                "trusted_cas": ["own", "central B"],
            }
        )
    )
    assert disk_value == {"use_system_wide_cas": False, "trusted_cas": ["central B", "own"]}


@pytest.mark.usefixtures("request_context")
def test_the_global_value_offers_no_central_cas() -> None:
    disk_value = {"use_system_wide_cas": True, "trusted_cas": ["central A"]}
    assert (
        _shown_trusted_cas(["central A"], disk_value, edits_site_specific_value=False) == disk_value
    )


def test_check_mk_exit_status_accepts_agent_warnings_for_special_agents() -> None:
    value = CheckMkExitStatus.valuespec.transform_value(
        {"individual": {"special": {"warnings": 2}}}
    )
    CheckMkExitStatus.valuespec.validate_datatype(value, "")
    CheckMkExitStatus.valuespec.validate_value(value, "")


def test_check_mk_exit_status_migration_fills_in_former_defaults() -> None:
    assert CheckMkExitStatus.valuespec.transform_value(
        {"overall": {}, "individual": {"snmp": {"timeout": 0}}}
    ) == {
        "overall": {
            "warnings": 1,
            "connection": 2,
            "timeout": 2,
            "exception": 3,
            "missing_sections": 1,
        },
        "individual": {"snmp": {"warnings": 1, "connection": 2, "timeout": 0, "exception": 3}},
    }


def test_check_mk_exit_status_factory_default_is_valid() -> None:
    value = CheckMkExitStatus.factory_default
    CheckMkExitStatus.valuespec.validate_datatype(value, "")
    CheckMkExitStatus.valuespec.validate_value(value, "")


@pytest.mark.parametrize(
    "stored, expected",
    [
        pytest.param(6556, {"port": 6556}, id="port"),
        pytest.param({"port": 6556}, {"port": 6556}, id="already migrated"),
    ],
)
def test_agent_ports_migration(stored: object, expected: object) -> None:
    assert AgentPorts.valuespec.transform_value(stored) == expected


@pytest.mark.parametrize(
    "stored, expected",
    [
        pytest.param("secret", {"passphrase": "secret"}, id="passphrase"),
        pytest.param(None, {"passphrase": None}, id="no encryption"),
        pytest.param(False, {"passphrase": None}, id="default of agents baked before"),
        pytest.param(
            {"passphrase": "secret", "use_regular": "enforce", "use_realtime": "enforce"},
            {"passphrase": "secret"},
            id="Checkmk 2.1 format",
        ),
        pytest.param({"passphrase": "secret"}, {"passphrase": "secret"}, id="already migrated"),
    ],
)
def test_agent_encryption_migration(stored: object, expected: object) -> None:
    assert AgentEncryption.valuespec.transform_value(stored) == expected


@pytest.mark.parametrize(
    "stored, expected",
    [
        pytest.param(
            ["10.0.0.1", "10.1.0.0/16"],
            {"allowed_addresses": ["10.0.0.1", "10.1.0.0/16"]},
            id="addresses",
        ),
        pytest.param([], {"allowed_addresses": []}, id="all addresses allowed"),
        pytest.param(
            {"allowed_addresses": ["10.0.0.1"]},
            {"allowed_addresses": ["10.0.0.1"]},
            id="already migrated",
        ),
    ],
)
def test_only_from_migration(stored: object, expected: object) -> None:
    assert AgentConfigOnlyFrom.valuespec.transform_value(stored) == expected


def _periodic_discovery_rule(rediscovery: dict[str, object]) -> dict[str, object]:
    return {
        "check_interval": 120.0,
        "severity_unmonitored": 2,
        "severity_vanished": 1,
        "severity_changed_service_labels": 1,
        "severity_changed_service_params": 1,
        "severity_new_host_label": 1,
        "inventory_rediscovery": rediscovery,
    }


def test_update_removes_the_option_vanished_clustered_services_from_periodic_discovery() -> None:
    rediscovery = {
        "mode": (
            "custom",
            {
                "add_new_services": True,
                "remove_vanished_services": False,
                "update_changed_service_labels": True,
                "update_changed_service_parameters": True,
                "update_host_labels": True,
            },
        ),
        "group_time": 900,
        "excluded_time": [((9, 0), (12, 0))],
        "activation": False,
    }

    value = PeriodicDiscovery.valuespec.transform_value(
        _periodic_discovery_rule({**rediscovery, "keep_clustered_vanished_services": True})
    )

    assert value == _periodic_discovery_rule(rediscovery)
