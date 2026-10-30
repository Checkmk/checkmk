#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The dataset tool can enumerate every ruleset of this checkout.

Run in the test target of every edition (rule_values_test.bzl), on the same
fixtures the update check uses. A release branch carries this test, so the
enumeration is known to handle every form of the release before the datasets
of the release are made (dataset/README.md). Without leaf variants: the
defects this finds, a form spec class the enumeration knows only the default
of and a crash on a model, do not depend on the leaf values, and the
enumeration is minutes faster without them.
"""

import pytest

from tests.integration.update_rule_values.dataset.value_enumeration import (
    enumerate_registry,
    Report,
)


@pytest.mark.usefixtures("request_context", "automation_results", "seeded_site")
def test_every_ruleset_of_this_checkout_can_be_enumerated() -> None:
    report = Report()
    enumerate_registry(report, leaf_variants=False)
    assert not report.defects(), "\n".join(
        [
            "the dataset tool (dataset/make_dataset.py) cannot make a dataset of this checkout:",
            *report.defects(),
        ]
    )
