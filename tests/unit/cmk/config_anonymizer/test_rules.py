#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Rule conditions that name service items have to be anonymized like the items themselves."""

import logging
from pathlib import Path

import pytest

from cmk.checkengine.plugins import AutocheckEntry, CheckPluginName
from cmk.config_anonymizer.interface import AnonInterface
from cmk.config_anonymizer.plugins.autochecks import _anonymize_auto_check
from cmk.config_anonymizer.plugins.rules import _anonymize_service_id


def _anon_interface() -> AnonInterface:
    return AnonInterface(Path("test"), {}, logging.getLogger("test"))


@pytest.mark.usefixtures("patch_omd_site")
def test_an_identity_condition_names_the_anonymized_service() -> None:
    """The rule has to keep naming the service it named, which the autochecks decide"""
    anon_interface = _anon_interface()

    anonymized = _anonymize_service_id(
        [{"check_plugin_name": "df", "item": ("exact", "/mnt/customer-data")}], anon_interface
    )
    anonymized_entry = _anonymize_auto_check(
        anon_interface, AutocheckEntry(CheckPluginName("df"), "/mnt/customer-data", {}, {})
    )

    assert anonymized == [
        {
            "check_plugin_name": str(anonymized_entry.check_plugin_name),
            "item": ("exact", anonymized_entry.item),
        }
    ]
    assert "customer-data" not in str(anonymized)


@pytest.mark.usefixtures("patch_omd_site")
def test_an_identity_condition_naming_any_item_is_kept_as_it_is() -> None:
    """Naming any item names no item, so there is nothing in such an entry to hide."""
    assert _anonymize_service_id(
        {"$nor": [{"check_plugin_name": "uptime", "item": ("any", None)}]}, _anon_interface()
    ) == {"$nor": [{"check_plugin_name": "uptime", "item": ("any", None)}]}


def test_a_rule_that_names_no_identity_stays_that_way() -> None:
    assert _anonymize_service_id(None, _anon_interface()) is None


def test_an_identity_condition_of_an_unknown_shape_is_refused() -> None:
    """Letting a shape we do not understand pass would publish whatever it holds"""
    with pytest.raises(ValueError, match="Unknown service identity condition"):
        _anonymize_service_id(
            {"$or": [{"check_plugin_name": "df", "item": ("exact", "/mnt/customer-data")}]},  # type: ignore[arg-type]
            _anon_interface(),
        )
