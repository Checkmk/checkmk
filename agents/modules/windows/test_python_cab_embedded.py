# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import json

import pytest
from python_cab_embedded import (
    embedded_components,
    EmbeddedComponent,
    EmbeddedComponentError,
    normalized,
)

_VENV_PIP = ".venv/Lib/site-packages/pip/_vendor/vendor.txt"
_BASE_PIP = "Lib/site-packages/pip/_vendor/vendor.txt"
_CRYPTOGRAPHY_SBOMS = ".venv/Lib/site-packages/cryptography-51.0.1.dist-info/sboms"


def _by_purl(components: list[EmbeddedComponent]) -> dict[str, EmbeddedComponent]:
    return {c.purl: c for c in components}


def _sbom(components: list[dict[str, object]]) -> bytes:
    return json.dumps({"bomFormat": "CycloneDX", "components": components}).encode()


def test_cab_member_names_are_paths_from_the_cab_root() -> None:
    assert normalized("\\.venv\\pyvenv.cfg") == ".venv/pyvenv.cfg"


def test_packages_vendored_by_pip_are_listed() -> None:
    vendor_txt = b"CacheControl==0.14.4\nrequests==2.34.2\n    certifi==2026.6.17\n# comment\n"

    components = _by_purl(embedded_components({_VENV_PIP: vendor_txt}))

    assert sorted(components) == [
        "pkg:pypi/cachecontrol@0.14.4",
        "pkg:pypi/certifi@2026.6.17",
        "pkg:pypi/requests@2.34.2",
    ]


def test_pip_vendored_requirement_without_version_is_rejected() -> None:
    with pytest.raises(EmbeddedComponentError, match="pins no version"):
        embedded_components({_VENV_PIP: b"distlib\n"})


def test_pip_in_base_install_and_venv_is_one_component_with_both_paths() -> None:
    components = embedded_components({_VENV_PIP: b"distro==1.9.0\n", _BASE_PIP: b"distro==1.9.0\n"})

    assert components == [
        EmbeddedComponent(
            purl="pkg:pypi/distro@1.9.0",
            license=None,
            cpe=None,
            paths=frozenset({_VENV_PIP, _BASE_PIP}),
        )
    ]


def test_components_of_a_wheels_own_sbom_are_listed_without_artifact_qualifiers() -> None:
    sbom = _sbom(
        [
            {
                "purl": "pkg:cargo/asn1@0.25.1?download_url=https://example.com/asn1.crate",
                "licenses": [{"expression": "BSD-3-Clause"}],
                "components": [
                    {"purl": "pkg:cargo/pem@4.0.0", "licenses": [{"license": {"id": "MIT"}}]}
                ],
            },
            {"name": "no purl, nothing to list"},
        ]
    )

    components = _by_purl(embedded_components({f"{_CRYPTOGRAPHY_SBOMS}/rust.json": sbom}))

    assert {purl: c.license for purl, c in components.items()} == {
        "pkg:cargo/asn1@0.25.1": "BSD-3-Clause",
        "pkg:cargo/pem@4.0.0": "MIT",
    }


def test_openssl_named_by_a_wheels_sbom_gets_license_and_cpe() -> None:
    sbom = _sbom([{"purl": "pkg:generic/openssl@4.1.1?download_url=https://example.com/o.tgz"}])

    components = embedded_components({f"{_CRYPTOGRAPHY_SBOMS}/sbom.json": sbom})

    assert components == [
        EmbeddedComponent(
            purl="pkg:generic/openssl@4.1.1",
            license="Apache-2.0",
            cpe="cpe:2.3:a:openssl:openssl:4.1.1:*:*:*:*:*:*:*",
            paths=frozenset({f"{_CRYPTOGRAPHY_SBOMS}/sbom.json"}),
        )
    ]


def test_sbom_in_another_format_is_rejected() -> None:
    with pytest.raises(EmbeddedComponentError, match="only CycloneDX"):
        embedded_components({f"{_CRYPTOGRAPHY_SBOMS}/sbom.json": b'{"spdxVersion": "SPDX-2.3"}'})


def test_pypi_names_are_spelled_canonically() -> None:
    components = embedded_components({_VENV_PIP: b"pyproject_hooks==1.2.0\n"})

    assert [c.purl for c in components] == ["pkg:pypi/pyproject-hooks@1.2.0"]
