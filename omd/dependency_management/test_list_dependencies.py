# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Check how the dependency sources are turned into components."""

import json
from pathlib import Path

from cyclonedx import Component, LicenseInfo, PUrl, SPDXId
from list_dependencies import PackageMetadata, read_manifests


def test_wheel_artifact_qualifiers_are_dropped_from_pypi_purls() -> None:
    metadata = PackageMetadata.model_validate(
        {
            "attributes": {},
            "label": "@@rules_python++pip+cmk_requirements_314_aiohttp//:package_metadata",
            "purl": (
                "pkg:pypi/aiohttp@3.14.3"
                "?repository_url=https://pypi.org/simple/aiohttp/"
                "&file_name=aiohttp-3.14.3-cp314-cp314-manylinux2014_x86_64.whl"
            ),
        }
    )

    assert metadata.component().purl == PUrl(type_="pypi", name="aiohttp", version="3.14.3")


def test_qualifiers_of_other_package_types_are_kept() -> None:
    metadata = PackageMetadata.model_validate(
        {
            "attributes": {},
            "label": "@@perl-modules+//:Perl-OSType-1.008.-package_metadata",
            "purl": "pkg:cpan/Perl-OSType@1.008?repository_url=https://cpan.metacpan.org/",
        }
    )

    assert metadata.component().purl == PUrl(
        type_="cpan",
        name="Perl-OSType",
        version="1.008",
        qualifiers=frozenset({("repository_url", "https://cpan.metacpan.org/")}),
    )


def test_components_embedded_in_the_python_cab_are_read(tmp_path: Path) -> None:
    manifest = tmp_path / "python_cab_embedded.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "purl": "pkg:generic/openssl@4.1.1",
                    "license": "Apache-2.0",
                    "cpe": "cpe:2.3:a:openssl:openssl:4.1.1:*:*:*:*:*:*:*",
                    "paths": ["a.dist-info/sboms/sbom.json"],
                },
                {
                    "purl": "pkg:pypi/distro@1.9.0",
                    "license": None,
                    "cpe": None,
                    "paths": ["pip/_vendor/vendor.txt"],
                },
            ]
        )
    )

    assert read_manifests([manifest]) == [
        Component(
            type_="library",
            purl=PUrl(type_="generic", name="openssl", version="4.1.1"),
            files=frozenset({Path("a.dist-info/sboms/sbom.json")}),
            license_info=LicenseInfo(SPDXId("Apache-2.0"), None),
            cpe="cpe:2.3:a:openssl:openssl:4.1.1:*:*:*:*:*:*:*",
        ),
        Component(
            type_="library",
            purl=PUrl(type_="pypi", name="distro", version="1.9.0"),
            files=frozenset({Path("pip/_vendor/vendor.txt")}),
        ),
    ]


def test_crates_linked_into_rust_binaries_are_cargo_components(tmp_path: Path) -> None:
    manifest = tmp_path / "agent_controller.rust_crates.json"
    manifest.write_text(
        json.dumps(
            {
                "binaries": ["//packages/cmk-agent-ctl:cmk-agent-ctl-musl"],
                "crates": [{"name": "clap", "version": "4.5.45"}],
            }
        )
    )

    assert read_manifests([manifest]) == [
        Component(
            type_="library",
            purl=PUrl(type_="cargo", name="clap", version="4.5.45"),
            files=frozenset({manifest}),
            labels=frozenset({"//packages/cmk-agent-ctl:cmk-agent-ctl-musl"}),
        )
    ]
