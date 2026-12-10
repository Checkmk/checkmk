#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
from pathlib import Path
from unittest import mock

from omdlib.site_user import set_environment


def test_environment_file_value_may_contain_equals_sign(tmp_path: Path) -> None:
    environment_file = tmp_path / "sites" / "heute" / "etc" / "environment"
    environment_file.parent.mkdir(parents=True)
    environment_file.write_text('URL="http://example.com/path?a=1&b=2"\n')

    with mock.patch.dict(os.environ):
        set_environment("heute", {}, omd_path=tmp_path)
        url = os.environ.get("URL")

    assert url == "http://example.com/path?a=1&b=2"
