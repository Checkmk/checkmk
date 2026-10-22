#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from tests.testlib.common.utils2 import run
from tests.testlib.system.site import Site


@pytest.mark.usefixtures("remote_site_2")
def test_status_covers_exactly_the_selected_sites(central_site: Site, remote_site: Site) -> None:
    result = run(
        ["omd", "status", "--bare", "--site", central_site.id, "--site", remote_site.id],
        sudo=True,
        check=False,
    )

    assert {line for line in result.stdout.splitlines() if line.startswith("[")} == {
        f"[{central_site.id}]",
        f"[{remote_site.id}]",
    }


@pytest.mark.parametrize("command", ["status", "rm"])
def test_selecting_a_nonexistent_site_fails(central_site: Site, command: str) -> None:
    result = run(
        ["omd", command, "--site", central_site.id, "--site", "nonexistent"],
        sudo=True,
        check=False,
        input_="no\n",
    )

    assert (result.returncode, result.stdout, result.stderr) == (
        1,
        "",
        "omd: The site 'nonexistent' does not exist.\n",
    )
