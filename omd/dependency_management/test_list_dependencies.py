# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Check how the dependency sources are turned into components."""

import json
from pathlib import Path

from cyclonedx import Component, LicenseInfo, PUrl, SPDXId
from list_dependencies import read_manifests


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
