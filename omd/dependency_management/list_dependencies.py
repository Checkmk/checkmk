# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, IO

import toml
import yaml
from cyclonedx import Component, Hash, LicenseInfo, PUrl, SPDXId
from pnpm_parser import read_pnpm_lock
from pydantic import BaseModel, ConfigDict, Field, PlainValidator


@dataclass(frozen=True)
class _Args:
    bazel_info: Path | None
    out: Path
    manifests: list[Path]


class LicenseKind(BaseModel):
    model_config = ConfigDict(extra="forbid")

    identifier: SPDXId
    name: str


class LicenseData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: LicenseKind
    label: str
    text: Path | None = None

    def read(self) -> str | None:
        if self.text is None:
            return None
        return self.text.read_text()


class CpeData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpe: str


class PackageMetadataAttributes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    license_data_path: Path | None = Field(
        validation_alias="build.bazel.attribute.license", default=None
    )
    cpe_data_path: Path | None = Field(
        validation_alias="com.checkmk.dependency_management.cpe", default=None
    )

    def license_data(self) -> LicenseData | None:
        if self.license_data_path is None:
            return None
        return LicenseData.model_validate_json(self.license_data_path.read_text())

    def cpe(self) -> str | None:
        if self.cpe_data_path is None:
            return None
        return CpeData.model_validate_json(self.cpe_data_path.read_text()).cpe


# rules_python (since 2.1.0) qualifies the purls of the wheels it fetches with
# `repository_url` and `file_name`.  Those describe the single artifact we happened to
# download for one platform, not the package itself, so keeping them would split e.g.
# aiohttp into two components (one from runtime-requirements.txt, one from the SBOM) and
# make the latter unmatchable against our license and vulnerability data, which is keyed
# by a bare pkg:pypi/<name>@<version>.
#
# We only do this for pypi, where the same name and version really is the same package:
# the wheels which carry a purl all come from the cmk_requirements hub, which fetches
# them from rules_python's default index, pypi.org, and no requirements file of ours
# declares another index.  For other purl types we have no such knowledge, so we leave
# their qualifiers alone.
_WHEEL_ARTIFACT_QUALIFIERS = ("file_name", "repository_url")

# gazelle's go_deps qualifies module purls with the go.sum `checksum`.  As with the
# wheel qualifiers above it describes the artifact rather than the package: a Go module
# path and version already identify it uniquely, and the checksum is canonical for that
# pair.  Keeping it would key our license data by the go.sum entry, so regenerating
# go.sum would invalidate every Go dependency at once - including the ones whose version
# never changed.
_GO_MODULE_ARTIFACT_QUALIFIERS = ("checksum",)


def _canonical_purl(purl: PUrl) -> PUrl:
    """Drop qualifiers that describe the downloaded artifact, not the package."""
    match purl.type_:
        case "pypi":
            return purl.without_qualifiers(_WHEEL_ARTIFACT_QUALIFIERS)
        case "golang":
            return purl.without_qualifiers(_GO_MODULE_ARTIFACT_QUALIFIERS)
        case _:
            return purl


class PackageMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attributes: PackageMetadataAttributes
    label: str
    purl: str

    def component(self) -> Component:
        purl = PUrl.from_str(self.purl)
        return Component(
            type_="library",
            purl=_canonical_purl(purl),
            labels=frozenset({self.label}),
            license_info=LicenseInfo(
                id_=SPDXId(license_data.kind.identifier), text=license_data.read()
            )
            if (license_data := self.attributes.license_data())
            else None,
            cpe=self.attributes.cpe(),
        )


class Dependency(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: Path

    def read(self) -> PackageMetadata:
        return PackageMetadata.model_validate_json(self.metadata.read_text())


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deps: list[Dependency]

    def components(self) -> set[Component]:
        return {bazel_dep.read().component() for bazel_dep in self.deps}


class RequirementsTxtParser:
    @dataclass
    class Info:
        name: str
        version: str
        hashes: list[str]

    def __init__(self, path: Path) -> None:
        self.continuing = False
        self.info: dict[str, RequirementsTxtParser.Info] = {}
        self._path = path

    def parse(self) -> None:
        with self._path.open() as rfile:
            self._parse_file(rfile)

    def _parse_file(self, requirements_file: IO[str]) -> None:
        while line := requirements_file.readline():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if line.strip().startswith("--"):
                assert line.strip().startswith("--index-url")
                continue

            # e.g. pyjwt[crypto], pydantic-ai-slim[anthropic, openai]
            line = re.sub(r"\[.+\]", "", line)
            name_version = line.replace(" @ git+", "==git+").split(maxsplit=1)[0]
            try:
                name, version = name_version.split("==", 1)
            except ValueError as e:
                e.add_note(f"failed to parse line: {line=} {name_version=}")
                raise

            info = self.Info(
                name=re.sub(r"\[\w+\]", "", name),
                version=version,
                hashes=[],
            )

            while line.rstrip().endswith("\\"):
                line = requirements_file.readline()
                info.hashes.append(self._parse_continuing_line(line))
            self.info[info.name] = info

    @staticmethod
    def _parse_continuing_line(line: str) -> str:
        assert line.strip().startswith("--hash=sha256:")
        return line.strip().removeprefix("--hash=sha256:").removesuffix("\\").strip()

    def components(self) -> list[Component]:
        return [
            Component(
                type_="library",
                purl=PUrl(
                    type_="pypi",
                    name=info.name,
                    version=info.version,
                ),
                hashes=frozenset(Hash(alg="SHA-256", content=h) for h in info.hashes),
                files=frozenset({self._path}),
            )
            for info in self.info.values()
        ]


class CustomManifestEntry(BaseModel):
    """A single hand-maintained dependency entry."""

    model_config = ConfigDict(extra="forbid")

    purl: Annotated[PUrl, PlainValidator(PUrl.from_str)]
    license_: SPDXId | None = Field(default=None, validation_alias="license")
    cpe: str | None = None
    comment: str | None = None
    path: Path | None = None

    def component(self, path: Path) -> Component:
        return Component(
            type_="library",
            purl=self.purl,
            files=frozenset({path}),
            license_info=LicenseInfo(id_=self.license_, text=None) if self.license_ else None,
            cpe=self.cpe,
        )


class CustomManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dependencies: list[CustomManifestEntry]


def read_custom_manifest(path: Path) -> list[Component]:
    """Read manual maintained dependency manifest

    used for not bazelized dependencies, e.g. windows agent, agent updater
    """
    manifest = CustomManifest.model_validate(yaml.safe_load(path.read_text()))
    return [entry.component(path) for entry in manifest.dependencies]


class _PythonCabEmbeddedEntry(BaseModel):
    """An entry of //agents/modules/windows:list_python_cab_embedded.py's output"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purl: str
    license: str | None
    cpe: str | None
    paths: list[str]


def read_python_cab_embedded(path: Path) -> list[Component]:
    """Read the components python-3.cab brings along inside its packages

    The paths are the files in the cab that name the component.
    """
    entries = [_PythonCabEmbeddedEntry.model_validate(e) for e in json.loads(path.read_text())]
    return [
        Component(
            type_="library",
            purl=PUrl.from_str(entry.purl),
            files=frozenset(Path(p) for p in entry.paths),
            license_info=LicenseInfo(SPDXId(entry.license), None) if entry.license else None,
            cpe=entry.cpe,
        )
        for entry in entries
    ]


def read_cargo_lock(path: Path) -> list[Component]:
    """Read a Cargo.lock file and return a list of components"""
    with path.open() as cargofile_fh:
        cargofile = toml.load(cargofile_fh)  # type: ignore[no-untyped-call]

    return [
        Component(
            type_="library",
            purl=PUrl(
                type_="cargo",
                name=details["name"],
                version=details["version"],
            ),
            hashes=frozenset({Hash(alg="SHA-256", content=details["checksum"])}),
            files=frozenset({path}),
        )
        for details in cargofile.get("package", [])
        if "source" in details
    ]


def read_rust_crates(path: Path) -> list[Component]:
    """Read the crates a rust_crate_list() found linked into its binaries"""
    crate_list = json.loads(path.read_text())
    return [
        Component(
            type_="library",
            purl=PUrl(type_="cargo", name=crate["name"], version=crate["version"]),
            files=frozenset({path}),
            labels=frozenset(crate_list["binaries"]),
        )
        for crate in crate_list["crates"]
    ]


def read_manifests(paths: list[Path]) -> list[Component]:
    components = []
    for path in paths:
        match path:
            case (
                Path(name="runtime-requirements.txt")
                | Path(name="requirements.txt")
                | Path(name="windows-requirements.txt")
            ):
                parser = RequirementsTxtParser(path)
                parser.parse()
                components.extend(parser.components())
            case Path(name="pnpm-lock.yaml"):
                components.extend(read_pnpm_lock(path))
            case Path(name="Cargo.lock"):
                components.extend(read_cargo_lock(path))
            case Path(name="manual_dependency_manifest.yml"):
                components.extend(read_custom_manifest(path))
            case Path(name="python_cab_embedded.json"):
                components.extend(read_python_cab_embedded(path))
            case Path(name=name) if name.endswith(".rust_crates.json"):
                components.extend(read_rust_crates(path))
            case _:
                raise NotImplementedError(f"Cannot handle manifest {path}")
    return components


def _parse_args() -> _Args:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bazel_info", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest", action="append", default=[], type=Path)
    args = parser.parse_args()
    return _Args(
        bazel_info=args.bazel_info,
        out=args.out,
        manifests=args.manifest,
    )


def _main() -> None:
    args = _parse_args()

    components = list[Component]()
    components.extend(read_manifests(args.manifests))

    if args.bazel_info:
        bom_config = Config.model_validate_json(args.bazel_info.read_text())
        components.extend(bom_config.components())

    with open(args.out, "w") as f:
        json.dump([c.model_dump(mode="json") for c in set(components)], f, indent=2)


if __name__ == "__main__":
    _main()
