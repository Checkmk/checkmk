#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from pathlib import Path, PurePosixPath

import pytest

from cwz.cmk_components import _all_paths, parse_arguments


def test_all_paths_are_the_files_and_their_directories() -> None:
    """Directories are derived from the files, the root is the empty path"""
    assert _all_paths(map(PurePosixPath, ("OWNERS", "a/b/c.py"))) == [
        PurePosixPath(path) for path in ("", "OWNERS", "a", "a/b", "a/b/c.py")
    ]


def test_validate_config_ignores_cache_file() -> None:
    """validate-config reads the branch from Gerrit, whatever --cache-mode says"""
    assert parse_arguments(["--cache-mode=always", "validate-config"]).cache_mode == "never"


# from cwz.cmk_components import main

# @pytest.mark.parametrize(
#     "section, expected_result",
#     [

# )
# def test_main(capsys) -> None:
#    assert not main(["--requests-vcr-file=cmk-components.yaml", "owners", "notifications/asciimail"])


if __name__ == "__main__":
    # Please keep these lines - they make TDD easy and have no effect on normal test runs.
    # Just set _PYTEST_RAISES=1 and run this file from your IDE and dive into the code.
    source_file_path = (
        (base := (test_file := Path(__file__)).parents[3])
        / test_file.parent.relative_to(base / "test/unit")
        / test_file.name[5:]  # strip "test_" prefix
    ).as_posix()
    assert pytest.main(["--doctest-modules", source_file_path]) in {0, 5}
    pytest.main(["-vvsx", __file__])
