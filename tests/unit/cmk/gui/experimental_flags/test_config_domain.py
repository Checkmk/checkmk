#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from cmk.flags.gui.global_config import ConfigDomainExperimentalFlags
from cmk.gui.watolib.config_domain_name import ConfigDomainRegistry


def test_the_domain_accepts_its_pre_3_0_ident() -> None:
    registry = ConfigDomainRegistry()
    registry.register(ConfigDomainExperimentalFlags())

    assert registry.renamed_ident("release_flags") == ConfigDomainExperimentalFlags.ident()
