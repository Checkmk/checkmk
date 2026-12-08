#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.gui.form_specs import get_visitor, RawDiskData, VisitorOptions
from cmk.gui.form_specs.unstable import PasswordStorePassword


@pytest.mark.usefixtures("with_admin_login")
@pytest.mark.parametrize(
    "second_slot",
    [
        pytest.param("", id="rule on disk"),
        pytest.param("1c142b2d01aa34e9", id="baked agent configuration with secret hash"),
    ],
)
def test_passwordstore_password_reads_the_password_id(second_slot: str) -> None:
    visitor = get_visitor(
        PasswordStorePassword(), VisitorOptions(migrate_values=True, mask_values=False)
    )

    _spec, frontend_value = visitor.to_vue(
        RawDiskData(("cmk_postprocessed", "stored_password", ("my_password", second_slot)))
    )

    assert frontend_value == "my_password"
