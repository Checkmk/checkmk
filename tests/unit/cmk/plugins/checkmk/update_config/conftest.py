#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from tests.testlib.unit.update_config_fixtures import (  # noqa: F401
    fixture_config,
    fixture_init_setup_git_repo,
    fixture_tree,
    flask_app,
    gui_cleanup_after_test,
    load_config,
    load_plugins,
    request_context,
    with_admin,
    with_admin_login,
    with_user,
    wsgi_app,
)

# The shared test bodies assert on behalf of the tests that call them and are imported
# by the test modules of every edition, so they need the rewrite the test modules get.
pytest.register_assert_rewrite("tests.unit.cmk.gui.helpers")
