#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from contextlib import contextmanager
from typing import override

from cmk.ccc.version import Edition
from cmk.gui.config import Config
from cmk.gui.customer import (
    ABCCustomerAPI,
    customer_api_registry,
    CustomerAPIStub,
    CustomerId,
    CustomerIdOrGlobal,
    SCOPE_GLOBAL,
)


class SiteOfACustomer(CustomerAPIStub):
    """Multi-tenancy as an edition with customers implements it."""

    site_customer: CustomerId = "customer_a"

    @classmethod
    @override
    def current_customer(cls, config: Config) -> CustomerIdOrGlobal:
        return cls.site_customer

    @classmethod
    @override
    def is_global(cls, customer_id: CustomerIdOrGlobal) -> bool:
        return customer_id is SCOPE_GLOBAL

    @classmethod
    @override
    def is_provider(cls, customer_id: CustomerIdOrGlobal) -> bool:
        return customer_id == "provider"


class SiteOfTheProvider(SiteOfACustomer):
    site_customer = "provider"


@contextmanager
def customer_api_of_local_site(
    customer_api: type[ABCCustomerAPI], local_edition: Edition
) -> Iterator[None]:
    edition_name = str(local_edition)
    registered_api = customer_api_registry[edition_name]
    customer_api_registry.register(customer_api(edition_name))
    try:
        yield
    finally:
        customer_api_registry.register(registered_api)
