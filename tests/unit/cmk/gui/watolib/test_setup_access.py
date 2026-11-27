#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import dataclasses

import pytest

from cmk.ccc.exceptions import MKGeneralException
from cmk.ccc.version import Edition
from cmk.gui.config import Config
from cmk.gui.customer import CustomerAPIStub
from cmk.gui.watolib.setup_access import ensure_provider_site, ensure_setup_enabled
from tests.testlib.unit.gui.customer import (
    customer_api_of_local_site,
    SiteOfACustomer,
    SiteOfTheProvider,
)


def test_disabled_setup_is_refused(load_config: Config) -> None:
    with pytest.raises(MKGeneralException):
        ensure_setup_enabled(dataclasses.replace(load_config, wato_enabled=False))


def test_enabled_setup_is_reachable(load_config: Config) -> None:
    ensure_setup_enabled(dataclasses.replace(load_config, wato_enabled=True))


def test_the_site_of_a_customer_is_refused(
    load_config: Config,
    test_edition: Edition,
) -> None:
    with (
        customer_api_of_local_site(SiteOfACustomer, test_edition),
        pytest.raises(MKGeneralException),
    ):
        ensure_provider_site(load_config)


def test_the_site_of_the_provider_is_reachable(
    load_config: Config,
    test_edition: Edition,
) -> None:
    with customer_api_of_local_site(SiteOfTheProvider, test_edition):
        ensure_provider_site(load_config)


def test_a_site_without_customers_is_reachable(
    load_config: Config,
    test_edition: Edition,
) -> None:
    with customer_api_of_local_site(CustomerAPIStub, test_edition):
        ensure_provider_site(load_config)
