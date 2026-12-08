#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Test for unwanted files in the python.cab"""

import json
import os
import re
from collections.abc import Iterable
from fnmatch import fnmatch
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest
from cab_members import members, unwanted
from cabarchive import CabArchive  # type: ignore[attr-defined]
from python_cab_embedded import embedded_components, normalized

_DENIED_BINARIES = {
    "sqlite3.dll",
    "_sqlite3.pyd",
}
_EXPECTED_PRESENT = {
    "python.exe",
    "libcrypto-3-x64.dll",
}


@pytest.fixture(scope="module", name="cab_archive")
def _cab_archive() -> CabArchive:
    return CabArchive(Path(os.environ["PYTHON_CAB"]).read_bytes())


def test_cab_contents(cab_archive: CabArchive) -> None:
    basenames = {m.rsplit("\\", 1)[-1].lower() for m in cab_archive}

    missing = _EXPECTED_PRESENT - basenames
    assert not missing, f"We are missing {','.join(missing)} from the cab"
    disallowed = _DENIED_BINARIES & basenames
    assert not disallowed, f"We have disallowed binaries {','.join(disallowed)} in the cab"


def test_venv_python_has_the_dlls_of_the_base_python(cab_archive: CabArchive) -> None:
    # The venv's python.exe runs with its own copy of python3XX.dll, and Windows
    # looks for the DLLs extension modules link against (python3.dll, and on 3.15
    # the python3t.dll of abi3t modules, both next to python3XX.dll at the root)
    # next to that copy, in .venv\Scripts.
    members = {m.replace("\\", "/").lstrip("/").lower() for m in cab_archive}
    base_dlls = {
        m for m in members if m.endswith(".dll") and not m.startswith(("dlls/", "lib/", ".venv/"))
    }

    missing = {m for m in base_dlls if f".venv/scripts/{m}" not in members}

    assert not missing, f"The venv lacks {', '.join(sorted(missing))} in .venv/Scripts"


def test_base_python_has_no_site_packages(cab_archive: CabArchive) -> None:
    # The agent runs the venv, which does not see the base interpreter's
    # site-packages: anything there would only ship as an unused second copy.
    members = {m.replace("\\", "/").lstrip("/") for m in cab_archive}

    base_site_packages = {m for m in members if m.lower().startswith("lib/site-packages/")} - {
        "Lib/site-packages/README.txt"
    }

    assert not base_site_packages, f"The base python has {sorted(base_site_packages)[:5]}"


def test_cab_ships_the_python_license(cab_archive: CabArchive) -> None:
    # The PSF license asks for its notice to be retained with Python.
    members = {m.replace("\\", "/").lstrip("/") for m in cab_archive}

    assert "LICENSE.txt" in members


def test_cab_leaves_out_what_no_cab_ships() -> None:
    shipped = unwanted(members(Path(os.environ["PYTHON_CAB"])))

    assert not shipped, f"The cab ships {sorted(shipped)[:5]}"


# The binaries of the interpreter itself, which python_cab_libraries.bzl does
# not declare: CPython's own DLLs and the MSVC runtime redistributed with them.
_INTERPRETER_DLLS = ("python3*.dll", "vcruntime*.dll")

# Version strings compiled into the binaries. A library that writes its version
# into the binary is checked against the declaration directly, which catches a
# python-build-standalone release that builds a different one than its
# downloads.json names.
_VERSION_PROBES = {
    "openssl": ("dlls/libcrypto-*.dll", re.compile(rb"OpenSSL (\d+\.\d+\.\d+[a-z]?) ")),
    "expat": ("dlls/pyexpat.pyd", re.compile(rb"expat_(\d+\.\d+\.\d+)")),
}


class _Library(TypedDict):
    """An entry of python_cab_libraries.bzl, as :python_cab_libraries_json writes it."""

    version: str
    license: str
    cpe: str
    evidence: list[str]
    pbs_entry: str | None
    checked_for_python: NotRequired[str]


@pytest.fixture(scope="module", name="declared_libraries")
def _declared_libraries() -> dict[str, _Library]:
    declared: dict[str, _Library] = json.loads(Path(os.environ["PYTHON_CAB_LIBRARIES"]).read_text())
    return declared


@pytest.fixture(scope="module", name="cab_paths")
def _cab_paths() -> set[str]:
    return members(Path(os.environ["PYTHON_CAB"]))


def _matching(paths: Iterable[str], pattern: str) -> list[str]:
    return sorted(p for p in paths if fnmatch(p, pattern))


def _contents(cab_archive: CabArchive, pattern: str) -> bytes:
    for member in cab_archive:
        if fnmatch(member.replace("\\", "/").lstrip("/").lower(), pattern):
            return bytes(cab_archive[member].buf)
    raise AssertionError(f"No cab member matches {pattern}")


def test_declared_libraries_are_in_the_cab(
    declared_libraries: dict[str, _Library], cab_paths: set[str]
) -> None:
    """A declared library whose files are gone is a component the BOM invents."""
    missing = {
        library: declared["evidence"]
        for library, declared in declared_libraries.items()
        if not any(_matching(cab_paths, pattern) for pattern in declared["evidence"])
    }

    assert not missing, (
        f"python_cab_libraries.bzl declares {sorted(missing)}, but the cab has none of "
        "their files: drop the entry, or fix the evidence patterns"
    )


def test_bundled_dlls_are_declared(
    declared_libraries: dict[str, _Library], cab_paths: set[str]
) -> None:
    """A native library entering the cab has to be declared for the BOM.

    The interpreter's own DLLs aside, a DLL outside site-packages is a library
    python-build-standalone builds CPython with. Extension modules (.pyd) are
    CPython's, and the libraries linked into them are declared by the .pyd they
    are evidenced by; a new third-party library arrives as its own DLL.
    """
    declared = {
        pattern for library in declared_libraries.values() for pattern in library["evidence"]
    } | set(_INTERPRETER_DLLS)
    bundled = {
        path
        for path in cab_paths
        if path.endswith(".dll") and "site-packages/" not in path and ".venv/" not in path
    }

    undeclared = {p for p in bundled if not any(fnmatch(p, pattern) for pattern in declared)}

    assert not undeclared, (
        f"The cab ships {sorted(undeclared)}, which python_cab_libraries.bzl does not "
        "declare: add an entry, so that the BOM lists the library"
    )


def test_declared_versions_are_the_pinned_ones(declared_libraries: dict[str, _Library]) -> None:
    """python-build-standalone builds the libraries; its downloads.json pins them."""
    downloads = json.loads(Path(os.environ["PBS_DOWNLOADS"]).read_text())

    wrong = {
        library: (declared["version"], pinned)
        for library, declared in declared_libraries.items()
        if declared["pbs_entry"]
        and declared["version"]
        != (
            pinned := (entry := downloads[declared["pbs_entry"]]).get("actual_version")
            or entry["version"]
        )
    }

    assert not wrong, (
        "python_cab_libraries.bzl is not the python-build-standalone release the cab is "
        f"built from, declared vs. pinned: {wrong}"
    )


def test_vendored_libraries_were_checked_for_this_python(
    declared_libraries: dict[str, _Library],
) -> None:
    """The libraries vendored in CPython's source tree change with the Python version."""
    python_version = os.environ["PYTHON_VERSION_WINDOWS"]

    unchecked = {
        library: declared.get("checked_for_python")
        for library, declared in declared_libraries.items()
        if not declared["pbs_entry"] and declared.get("checked_for_python") != python_version
    }

    assert not unchecked, (
        f"The cab is built from CPython {python_version}, python_cab_libraries.bzl "
        f"declares these libraries of CPython's source tree for {unchecked}: check their "
        "versions against Misc/sbom.spdx.json of the release, then update "
        "checked_for_python"
    )


def test_declared_versions_are_the_compiled_in_ones(
    declared_libraries: dict[str, _Library], cab_archive: CabArchive
) -> None:
    for library, (pattern, version_re) in _VERSION_PROBES.items():
        compiled_in = {m.decode() for m in version_re.findall(_contents(cab_archive, pattern))}

        assert compiled_in == {declared_libraries[library]["version"]}, (
            f"{pattern} in the cab is {sorted(compiled_in)}, python_cab_libraries.bzl "
            f"declares {declared_libraries[library]['version']}"
        )


# Native libraries that wheels link statically, found by their version string.
_STATIC_LIBRARY_PROBES = {
    "openssl": re.compile(rb"OpenSSL (\d+\.\d+\.\d+[a-z]?) "),
}


def test_libraries_linked_into_wheels_are_in_their_sbom(cab_archive: CabArchive) -> None:
    """The BOM takes a statically linked library from the wheel's PEP 770 SBOM.

    cryptography links its own OpenSSL into _rust.pyd and names it in its SBOM.
    Scanners on monitored hosts find it by its version string, so the BOM has to
    name the same version, and a wheel that stops declaring it must not drop it
    from the BOM unnoticed.
    """
    contents = {normalized(m): bytes(cab_archive[m].buf) for m in cab_archive}
    listed = {c.purl for c in embedded_components(contents)}
    linked = {
        (path, f"pkg:generic/{library}@{version.decode()}")
        for path, content in contents.items()
        if "/site-packages/" in path.lower() and path.lower().endswith(".pyd")
        for library, version_re in _STATIC_LIBRARY_PROBES.items()
        for version in version_re.findall(content)
    }

    assert linked, "No statically linked OpenSSL found: is the probe still right?"
    unlisted = sorted((path, purl) for path, purl in linked if purl not in listed)
    assert not unlisted, f"No wheel's SBOM names these statically linked libraries: {unlisted}"
