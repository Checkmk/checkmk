#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The order in which `omd create` runs the post-create scripts."""

from tests.testlib.common.repo import repo_path

_POST_CREATE = repo_path() / "omd/packages/check_mk/post-create"


def test_databases_exist_before_the_sample_config_is_created() -> None:
    # omd runs the scripts sorted by name. Saving the sample users opens
    # the OAuth database, so the schema manager must have created it.
    scripts = sorted(p.name for p in _POST_CREATE.iterdir())

    schema_manager = next(i for i, s in enumerate(scripts) if "schema-manager" in s)
    sample_config = next(i for i, s in enumerate(scripts) if "sample-config" in s)
    assert schema_manager < sample_config
