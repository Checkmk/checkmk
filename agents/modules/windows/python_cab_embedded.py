# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""The components python-3.cab brings along inside its packages

windows-requirements.txt, python_cab_libraries.bzl and the package metadata of the
build describe what the cab is made of. Two kinds of components come along inside
those packages:

* the packages pip vendors, listed in pip/_vendor/vendor.txt,
* what a wheel declares about itself in a PEP 770 SBOM, e.g. the Rust crates and
  the OpenSSL that cryptography links statically.

Both change with every bump of pip or of a wheel, so they are read from the cab
instead of being declared. Only the standard library is used here.
"""

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatch

# CPEs of native libraries that a wheel's SBOM names only by a generic purl.
_KNOWN_CPES: Mapping[str, str] = {
    "openssl": "cpe:2.3:a:openssl:openssl:{version}:*:*:*:*:*:*:*",
}


class EmbeddedComponentError(Exception):
    """A component of the cab cannot be described."""


@dataclass(frozen=True)
class EmbeddedComponent:
    purl: str
    license: str | None
    cpe: str | None
    paths: frozenset[str]


def normalized(member: str) -> str:
    r"""A cab member name such as "\.venv\pyvenv.cfg" as a path from the cab's root."""
    return member.replace("\\", "/").lstrip("/")


def embedded_components(members: Mapping[str, bytes]) -> list[EmbeddedComponent]:
    """The components inside the packages of the cab, one per purl.

    members maps the cab's normalized member names to their contents.
    """
    return _merge([*_pip_vendored_components(members), *_sbom_components(members)])


def _matching(members: Iterable[str], pattern: str) -> list[str]:
    # Windows file names are case-insensitive, and the cab does not care either.
    return sorted(m for m in members if fnmatch(m.lower(), pattern))


def _pypi_purl(name: str, version: str) -> str:
    # The purl spec spells pypi names normalized as in PEP 503.
    return f"pkg:pypi/{re.sub(r'[-_.]+', '-', name).lower()}@{version}"


def _pip_vendored_components(members: Mapping[str, bytes]) -> Iterator[EmbeddedComponent]:
    for vendor_txt in _matching(members, "*/pip/_vendor/vendor.txt"):
        for line in members[vendor_txt].decode("utf-8").splitlines():
            if not (requirement := line.split("#", 1)[0].strip()):
                continue
            name, separator, version = requirement.partition("==")
            if not separator:
                raise EmbeddedComponentError(f"{vendor_txt}: {requirement!r} pins no version")
            yield EmbeddedComponent(
                purl=_pypi_purl(name.strip(), version.strip()),
                license=None,
                cpe=None,
                paths=frozenset({vendor_txt}),
            )


def _sbom_components(members: Mapping[str, bytes]) -> Iterator[EmbeddedComponent]:
    """The components of the PEP 770 SBOMs that wheels bring along."""
    for sbom_path in _matching(members, "*.dist-info/sboms/*.json"):
        document = json.loads(members[sbom_path])
        if not isinstance(document, dict) or document.get("bomFormat") != "CycloneDX":
            raise EmbeddedComponentError(f"{sbom_path}: only CycloneDX SBOMs are supported")
        for component in _cyclonedx_components(document.get("components")):
            if not isinstance(raw_purl := component.get("purl"), str):
                continue
            # Qualifiers such as download_url describe the downloaded artifact,
            # not the package.
            purl = raw_purl.split("?", 1)[0].split("#", 1)[0]
            cpe = component.get("cpe")
            yield EmbeddedComponent(
                purl=purl,
                license=_cyclonedx_license(component) or _native_license(purl),
                cpe=cpe if isinstance(cpe, str) else _known_cpe(purl),
                paths=frozenset({sbom_path}),
            )


def _cyclonedx_components(components: object) -> Iterator[Mapping[str, object]]:
    if not isinstance(components, list):
        return
    for component in components:
        if isinstance(component, dict):
            yield component
            yield from _cyclonedx_components(component.get("components"))


def _cyclonedx_license(component: Mapping[str, object]) -> str | None:
    choices = component.get("licenses")
    expressions: list[str] = []
    for choice in choices if isinstance(choices, list) else []:
        if not isinstance(choice, dict):
            continue
        if isinstance(expression := choice.get("expression"), str):
            expressions.append(expression)
        elif isinstance(license_ := choice.get("license"), dict) and isinstance(
            license_id := license_.get("id"), str
        ):
            expressions.append(license_id)
    if not expressions:
        return None
    if len(expressions) == 1:
        return expressions[0]
    return " AND ".join(f"({e})" if " " in e else e for e in expressions)


def _generic_name_version(purl: str) -> tuple[str, str] | None:
    if not purl.startswith("pkg:generic/"):
        return None
    name, _, version = purl.removeprefix("pkg:generic/").partition("@")
    return name, version


def _known_cpe(purl: str) -> str | None:
    if (name_version := _generic_name_version(purl)) is None:
        return None
    name, version = name_version
    template = _KNOWN_CPES.get(name)
    return template.format(version=version) if template else None


def _native_license(purl: str) -> str | None:
    """The license of a native library whose SBOM entry names none."""
    if (name_version := _generic_name_version(purl)) is None:
        return None
    name, version = name_version
    if name == "openssl":
        return "Apache-2.0" if int(version.split(".", maxsplit=1)[0]) >= 3 else "OpenSSL"
    return None


def _merge(components: Iterable[EmbeddedComponent]) -> list[EmbeddedComponent]:
    """One component per purl, e.g. for the pip in the base install and the venv."""
    merged: dict[str, EmbeddedComponent] = {}
    for component in components:
        if (known := merged.get(component.purl)) is None:
            merged[component.purl] = component
            continue
        if known.license and component.license and known.license != component.license:
            raise EmbeddedComponentError(
                f"Conflicting licenses for {component.purl}: {known.license!r} != "
                f"{component.license!r}"
            )
        merged[component.purl] = EmbeddedComponent(
            purl=component.purl,
            license=known.license or component.license,
            cpe=known.cpe or component.cpe,
            paths=known.paths | component.paths,
        )
    return [merged[purl] for purl in sorted(merged)]
