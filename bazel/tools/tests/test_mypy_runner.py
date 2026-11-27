#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""The runner of the mypy aspect, rules_mypy's mypy_runner.py: its cache handling, which only
matters with `cache = True`, and its output, which nothing checks either."""

import os
import re
import subprocess
from pathlib import Path


def _runner() -> Path:
    runner = os.environ.get("MYPY_RUNNER")
    assert runner, "MYPY_RUNNER is unset: run this file through //bazel/tools:mypy_runner_test"
    return Path(runner).absolute()


def _run(
    work_dir: Path, cache_dir: Path | None, upstream_caches: list[Path], *srcs: str
) -> subprocess.CompletedProcess[bytes]:
    # Without a config file of its own, mypy would take one from a parent directory.
    mypy_ini = work_dir / "mypy.ini"
    mypy_ini.write_text("[mypy]\n")
    return subprocess.run(
        [
            _runner(),
            f"--mypy-ini={mypy_ini}",
            f"--output={work_dir / 'output.txt'}",
            *([] if cache_dir is None else [f"--cache-dir={cache_dir}"]),
            *(f"--upstream-cache={upstream}" for upstream in upstream_caches),
            *srcs,
        ],
        cwd=work_dir,
        check=False,
    )


def _cache_files(cache_dir: Path, module: str) -> list[Path]:
    return sorted(cache_dir.rglob(f"{module}.*"))


def _contents(cache_dir: Path) -> dict[Path, bytes]:
    return {file: file.read_bytes() for file in cache_dir.rglob("*") if file.is_file()}


def _is_same_file(file: Path, other: Path) -> bool:
    """Like Path.samefile, but without following symlinks, i.e. for hardlinks only."""
    stat, other_stat = file.lstat(), other.lstat()
    return (stat.st_dev, stat.st_ino) == (other_stat.st_dev, other_stat.st_ino)


def _as_in_a_sandbox(cache_dir: Path) -> Path:
    """A copy of the cache made of symlinks, as a Bazel sandbox presents the inputs of an action."""
    links = cache_dir.with_name(f"{cache_dir.name}_links")
    for file in sorted(cache_dir.rglob("*")):
        link = links / file.relative_to(cache_dir)
        if file.is_dir():
            link.mkdir(parents=True)
        else:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(file)
    return links


def _linked_anything(upstream_cache: Path, downstream_cache: Path) -> bool:
    return any(
        _is_same_file(file, downstream_cache / file.relative_to(upstream_cache))
        for file in _cache_files(upstream_cache, "builtins")
    )


def _upstream_and_downstream(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "upstream.py").write_text("VALUE: int = 1\n")
    (tmp_path / "downstream.py").write_text(
        "from upstream import VALUE\n\nDOUBLE: int = 2 * VALUE\n"
    )
    upstream_cache, downstream_cache = tmp_path / "upstream_cache", tmp_path / "downstream_cache"
    _run(tmp_path, upstream_cache, [], "upstream.py").check_returncode()
    return upstream_cache, downstream_cache


def test_cache_has_a_file_per_module_instead_of_a_database(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text("VALUE: int = 1\n")

    _run(tmp_path, tmp_path / "cache", [], "module.py").check_returncode()

    assert list((tmp_path / "cache").rglob("*.db")) == []
    assert _cache_files(tmp_path / "cache", "module"), "mypy wrote no cache file for the module"


def test_downstream_cache_shares_the_unchanged_files_of_the_upstream_cache(
    tmp_path: Path,
) -> None:
    upstream_cache, downstream_cache = _upstream_and_downstream(tmp_path)

    _run(
        tmp_path, downstream_cache, [_as_in_a_sandbox(upstream_cache)], "downstream.py"
    ).check_returncode()

    # mypy keeps the cache files of builtins, which both runs find at the same path, but may
    # update those of the checked modules.
    shared = [
        (file, downstream_cache / file.relative_to(upstream_cache))
        for file in _cache_files(upstream_cache, "builtins")
    ]
    assert shared, "mypy wrote no cache files for builtins, so nothing could be shared"
    assert {
        down: "copied" if down.read_bytes() == up.read_bytes() else "rewritten"
        for up, down in shared
        if not _is_same_file(up, down)
    } == {}


def test_rewriting_a_shared_file_leaves_the_upstream_cache_unchanged(tmp_path: Path) -> None:
    # This guards what the hardlinks rely on: mypy replaces a cache file instead of writing
    # into it.
    upstream_cache, downstream_cache = _upstream_and_downstream(tmp_path)
    before = _contents(upstream_cache)
    # A new size makes mypy see the change even within the same second, and rewrite the
    # cache files of the module.
    (tmp_path / "upstream.py").write_text("VALUE: int = 10\n")

    _run(
        tmp_path,
        downstream_cache,
        [_as_in_a_sandbox(upstream_cache)],
        "upstream.py",
        "downstream.py",
    ).check_returncode()

    assert [file for file, data in before.items() if file.read_bytes() != data] == []
    assert _linked_anything(upstream_cache, downstream_cache), (
        "the merge linked no file, so this test checks nothing"
    )
    assert [
        file
        for file in _cache_files(upstream_cache, "upstream")
        if not _is_same_file(file, downstream_cache / file.relative_to(upstream_cache))
    ], "mypy rewrote no cache file of the changed module, so this test checks nothing"


def test_merging_upstream_caches_with_the_same_module_leaves_them_unchanged(
    tmp_path: Path,
) -> None:
    # Upstream caches can hold different cache files for the same module, e.g. after mypy
    # recorded different paths. The downstream cache can link only one of them.
    (tmp_path / "shared.py").write_text("VALUE: int = 1\n")
    first_cache, second_cache = tmp_path / "first_cache", tmp_path / "second_cache"
    downstream_cache = tmp_path / "downstream_cache"
    _run(tmp_path, first_cache, [], "shared.py").check_returncode()
    (tmp_path / "shared.py").write_text("VALUE: int = 10\n")
    _run(tmp_path, second_cache, [], "shared.py").check_returncode()
    before = _contents(first_cache) | _contents(second_cache)
    (tmp_path / "downstream.py").write_text("DOUBLE: int = 2\n")

    _run(
        tmp_path,
        downstream_cache,
        [_as_in_a_sandbox(first_cache), _as_in_a_sandbox(second_cache)],
        "downstream.py",
    ).check_returncode()

    assert [file for file, data in before.items() if file.read_bytes() != data] == []
    assert _linked_anything(first_cache, downstream_cache) or _linked_anything(
        second_cache, downstream_cache
    ), "the merge linked no file, so this test checks nothing"
    assert [
        file
        for file in _cache_files(first_cache, "shared")
        if file.read_bytes() != (second_cache / file.relative_to(first_cache)).read_bytes()
    ], "both upstream caches hold the same files for the module, so this test checks nothing"


def test_recording_missing_stubs_leaves_those_of_the_upstream_cache_unchanged(
    tmp_path: Path,
) -> None:
    upstream_cache, downstream_cache = _upstream_and_downstream(tmp_path)
    (upstream_cache / "missing_stubs").write_text("upstream\n")
    # mypy knows stubs for yaml, which the runner lacks, and writes missing_stubs in place.
    (tmp_path / "downstream.py").write_text("import yaml  # type: ignore\n")

    _run(
        tmp_path, downstream_cache, [_as_in_a_sandbox(upstream_cache)], "downstream.py"
    ).check_returncode()

    missing_stubs = downstream_cache / "missing_stubs"
    assert _linked_anything(upstream_cache, downstream_cache), (
        "the merge linked no file, so this test checks nothing"
    )
    assert missing_stubs.exists(), "mypy recorded no missing stubs, so this test checks nothing"
    assert "types-PyYAML" in missing_stubs.read_text()
    assert (upstream_cache / "missing_stubs").read_text() == "upstream\n"


def test_findings_name_their_column(tmp_path: Path) -> None:
    (tmp_path / "module.py").write_text('VALUE: int = "one"\n')

    result = _run(tmp_path, None, [], "module.py")

    output = (tmp_path / "output.txt").read_text()
    assert result.returncode == 1
    assert re.search(r"^module\.py:1:\d+: error: ", output, re.MULTILINE), output
