#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import hashlib
import json
import shutil
import sys
import tempfile
from argparse import ArgumentParser, BooleanOptionalAction
from argparse import Namespace as Args
from collections.abc import Iterator
from pathlib import Path
from typing import get_args, Literal, NamedTuple

import requests

sys.path.insert(0, Path(__file__).parent.parent.parent.as_posix())
from tests.testlib.package_manager import ABCPackageManager, code_name

from cmk.ccc.version import Edition, Version

from buildscripts.scripts.lib.common import flatten, load_editions_file
from buildscripts.scripts.lib.registry import (
    Credentials,
    DockerImage,
    edition_to_registry,
    get_credentials,
    get_default_registries,
    Registry,
)

HTTP_STATUS_OK = 200

UseCase = Literal["release", "daily", "weekly"]
MetaFileExtension = Literal["json", "csv"]


def get_url(version: Version) -> str:
    if version.release_candidate.value:
        return f"https://tstbuilds-artifacts.lan.tribe29.com/{version.version_rc_aware}"
    return f"https://download.checkmk.com/checkmk/{version.version_rc_aware}"


def hash_file(artifact_name: str) -> str:
    return f"{artifact_name}.hash"


def build_source_artifacts(
    version: Version, loaded_yaml: dict, use_case: UseCase
) -> Iterator[tuple[str, bool]]:
    for edition, config in loaded_yaml["editions"].items():
        if not config.get(use_case):
            continue
        file_name = f"check-mk-{edition}-{version.version_without_rc}.{Edition.from_long_edition(edition).short}.tar.gz"
        internal_only = edition in loaded_yaml.get("internal_editions", [])
        yield file_name, internal_only
        yield hash_file(file_name), internal_only


def build_docker_artifacts(
    version: Version, loaded_yaml: dict, use_case: UseCase
) -> Iterator[tuple[str, bool]]:
    for edition, config in loaded_yaml["editions"].items():
        if not config.get(use_case):
            continue
        file_name = f"check-mk-{edition}-docker-{version.version_without_rc}.tar.gz"
        bom_file_name = meta_file_name(
            docker_pseudo_edition(edition), version.version_without_rc, "json"
        )
        internal_only = edition in loaded_yaml.get("internal_editions", [])
        for name in (file_name, bom_file_name):
            yield name, internal_only
            yield hash_file(name), internal_only


def build_docker_image_name_and_registry(
    args: Args, loaded_yaml: dict, registries: list[Registry], use_case: UseCase
) -> Iterator[tuple[DockerImage, str, Registry]]:
    def build_folder(ed: str) -> str:
        # TODO: Merge with build-cmk-container.py
        match ed:
            case "raw" | "cloud" | "managed":
                return "checkmk/"
            case "enterprise":
                return f"{ed}/"
            case "saas":
                return ""
            case _:
                raise RuntimeError(f"Unknown edition {ed}")

    for edition, config in loaded_yaml["editions"].items():
        if not config.get(use_case):
            continue
        registry = edition_to_registry(edition, registries)
        yield (
            DockerImage(tag=args.version, image_name=f"{build_folder(edition)}check-mk-{edition}"),
            edition,
            registry,
        )


def build_package_artifacts(
    args: Args, use_case: UseCase, loaded_yaml: dict
) -> Iterator[tuple[str, bool]]:
    for edition, config in loaded_yaml["editions"].items():
        if not config.get(use_case):
            continue
        for distro in flatten(loaded_yaml["editions"][edition][use_case]):
            package_name = ABCPackageManager.factory(code_name(distro)).package_name(
                Edition.from_long_edition(edition), version=args.version
            )
            internal_only = distro in loaded_yaml.get(
                "internal_distros", []
            ) or edition in loaded_yaml.get("internal_editions", [])
            yield package_name, internal_only
            yield hash_file(package_name), internal_only


# The BOM of the Windows agent's python-3.cab, the same for all editions.
WINDOWS_AGENT_PYTHON_PSEUDO_EDITION = "windows-agent-python"
# The BOM of the agent updater (cmk-update-agent), the same for all editions that
# ship it.
AGENT_UPDATER_PSEUDO_EDITION = "agent-updater"
# The BOMs of the agent's Rust binaries cmk-agent-ctl and mk-sql.
RUST_AGENT_BINARY_PSEUDO_EDITIONS = ("agent-controller", "mk-sql")
# Pseudo editions that only come with a JSON BOM.
BOM_ONLY_PSEUDO_EDITIONS = (
    WINDOWS_AGENT_PYTHON_PSEUDO_EDITION,
    AGENT_UPDATER_PSEUDO_EDITION,
    *RUST_AGENT_BINARY_PSEUDO_EDITIONS,
)


def meta_file_name(edition: str, version: str, extension: MetaFileExtension) -> str:
    return f"check-mk-{edition}-{version}-bill-of-materials.{extension}"


def docker_pseudo_edition(edition: str) -> str:
    """The BOM of an edition's Docker image is published as a pseudo edition"""
    return f"{edition}-docker"


def build_meta_artifacts(
    version: Version, loaded_yaml: dict, use_case: UseCase
) -> Iterator[tuple[str, bool]]:
    for edition, config in loaded_yaml["editions"].items():
        if not config.get(use_case):
            continue
        bom_file_name = meta_file_name(edition, version.version_without_rc, "json")
        csv_file_name = meta_file_name(edition, version.version_without_rc, "csv")
        internal_only = edition in loaded_yaml.get("internal_editions", [])
        yield bom_file_name, internal_only
        yield hash_file(bom_file_name), internal_only
        yield csv_file_name, internal_only
        yield hash_file(csv_file_name), internal_only

    for pseudo_edition in BOM_ONLY_PSEUDO_EDITIONS:
        bom_file_name = meta_file_name(pseudo_edition, version.version_without_rc, "json")
        yield bom_file_name, False
        yield hash_file(bom_file_name), False


def build_meta_file_latest_mapping(
    args: Args, loaded_yaml: dict, file_type: MetaFileExtension
) -> dict[str, str]:
    base_version = Version.from_str(args.version).base
    return {
        meta_file_name(
            edition, f"{'' if args.version_agnostic else f'{base_version}-'}latest", file_type
        ): meta_file_name(edition, args.version, file_type)
        for edition in loaded_yaml["editions"]
        if edition not in loaded_yaml.get("internal_editions", [])
    }


def build_docker_meta_file_latest_mapping(args: Args, loaded_yaml: dict) -> dict[str, str]:
    base_version = Version.from_str(args.version).base
    latest = f"{'' if args.version_agnostic else f'{base_version}-'}latest"
    return {
        meta_file_name(docker_pseudo_edition(edition), latest, "json"): (
            meta_file_name(docker_pseudo_edition(edition), args.version, "json")
        )
        for edition in loaded_yaml["editions"]
        if edition not in loaded_yaml.get("internal_editions", [])
    }


def build_bom_only_latest_mapping(args: Args) -> dict[str, str]:
    base_version = Version.from_str(args.version).base
    return {
        meta_file_name(
            pseudo_edition,
            f"{'' if args.version_agnostic else f'{base_version}-'}latest",
            "json",
        ): meta_file_name(pseudo_edition, args.version, "json")
        for pseudo_edition in BOM_ONLY_PSEUDO_EDITIONS
    }


def build_csv_latest_mapping(args: Args, loaded_yaml: dict) -> dict[str, str]:
    base_version = Version.from_str(args.version).base
    return {
        meta_file_name(
            edition,
            f"{'' if args.version_agnostic else f'{base_version}-'}latest",
            "csv",
        ): meta_file_name(edition, args.version, "csv")
        for edition in loaded_yaml["editions"]
        if edition not in loaded_yaml.get("internal_editions", [])
    }


def file_exists_on_download_server(
    filename: str, version: Version, credentials: Credentials
) -> bool:
    url = f"{get_url(version)}/{filename}"
    sys.stdout.write(f"Checking for {url}...")
    if (
        requests.head(
            url,
            auth=(credentials.username, credentials.password),
            timeout=10,
        ).status_code
        != HTTP_STATUS_OK
    ):
        sys.stdout.write(" MISSING\n")
        return False
    sys.stdout.write(" AVAILABLE\n")
    return True


class ArtifactState(NamedTuple):
    missing: str = "ARTIFACT_MISSING"
    present: str = "ARTIFACT_PRESENT"


class AssertResult(NamedTuple):
    assertion_ok: bool
    message: str


def assert_presence_on_download_server(
    version: Version, internal_only: bool, artifact_name: str, credentials: Credentials
) -> AssertResult:
    # Release candidates upload all artifacts (including internal-only ones) to the internal tstbuild server, so every artifact must be present there.
    is_internal_only = internal_only and not version.release_candidate.value
    if file_exists_on_download_server(artifact_name, version, credentials) == is_internal_only:
        return AssertResult(
            assertion_ok=False,
            message=(
                f"{ArtifactState().present if is_internal_only else ArtifactState().missing}: "
                f"{artifact_name} should {'not ' if is_internal_only else ''}"
                "be available on download server!"
            ),
        )

    return AssertResult(assertion_ok=True, message="")


def assert_hash_matches_package_content(
    filename: str, version: Version, credentials: Credentials
) -> AssertResult:
    if filename.endswith("hash"):
        # Yes, we don't have hash file for hash files
        return AssertResult(assertion_ok=True, message="not applicable")

    base_url = get_url(version)
    url = f"{base_url}/{filename}"
    hash_url = f"{base_url}/{hash_file(filename)}"

    sys.stdout.write(f"Checking if {url}'s sha256sum matches {hash_url}...")

    with tempfile.TemporaryDirectory() as temp_dir:
        file_path = Path(temp_dir) / filename
        hash_path = Path(temp_dir) / f"{hash_file(filename)}"

        try:
            _download_file(url, credentials, file_path)
            _download_file(hash_url, credentials, hash_path)
        except requests.exceptions.HTTPError as http_error:
            return AssertResult(
                assertion_ok=False, message=f"Downloading file failed: {http_error}"
            )

        sha256 = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(4096), b""):
                sha256.update(chunk)

        # Read the expected hash from the hash file
        with open(hash_path) as f:
            expected_hash = f.read().strip().split()[0]

        if not sha256.hexdigest() == expected_hash:
            sys.stdout.write(" MISMATCH!\n")
            return AssertResult(
                assertion_ok=False, message=f"File's sha256 sum does not match the hash file {url}"
            )
        sys.stdout.write(" OK\n")
        return AssertResult(assertion_ok=True, message="")


def _download_file(url, credentials, destination):
    with requests.get(
        url, auth=(credentials.username, credentials.password), stream=True, timeout=20
    ) as r:
        r.raise_for_status()

        with open(destination, "wb") as f:
            shutil.copyfileobj(r.raw, f)


def assert_build_artifacts(args: Args, loaded_yaml: dict) -> None:
    credentials = get_credentials()
    version = Version.from_str(args.version)
    use_case = args.use_case

    if not args.skip_docker:
        registries = get_default_registries()

    results = []
    for artifact_name, internal_only in build_source_artifacts(version, loaded_yaml, use_case):
        results.append(
            assert_presence_on_download_server(version, internal_only, artifact_name, credentials)
        )
        if not internal_only:
            results.append(assert_hash_matches_package_content(artifact_name, version, credentials))

    for artifact_name, internal_only in build_package_artifacts(args, args.use_case, loaded_yaml):
        results.append(
            assert_presence_on_download_server(version, internal_only, artifact_name, credentials)
        )
        if not internal_only:
            results.append(assert_hash_matches_package_content(artifact_name, version, credentials))

    for artifact_name, internal_only in build_meta_artifacts(version, loaded_yaml, use_case):
        results.append(
            assert_presence_on_download_server(version, internal_only, artifact_name, credentials)
        )
        if not internal_only:
            results.append(assert_hash_matches_package_content(artifact_name, version, credentials))

    for artifact_name, internal_only in build_docker_artifacts(version, loaded_yaml, use_case):
        results.append(
            assert_presence_on_download_server(version, internal_only, artifact_name, credentials)
        )
        if not internal_only:
            results.append(assert_hash_matches_package_content(artifact_name, version, credentials))

    if not args.skip_docker:
        for image_name, edition, registry in build_docker_image_name_and_registry(
            args, loaded_yaml, registries, use_case
        ):
            image_exists = registry.image_exists(image_name, edition)
            results.append(
                AssertResult(
                    assertion_ok=image_exists,
                    message=f"{image_name} not found!" if not image_exists else "",
                )
            )

    errors = [r.message for r in results if not r.assertion_ok]

    print("ARTIFACTS_COUNTED: ", len(results))
    print("ARTIFACTS_ERRORS: ", len(errors))

    if errors:
        raise RuntimeError(
            f"The following {len(errors)} build artifacts errors were detected:\n"
            + "\n".join([str(e) for e in errors])
        )


# cloud images
# TODO


def dump_meta_artifacts_mapping(args: Args, loaded_yaml: dict) -> None:
    print(
        json.dumps(
            {
                **build_meta_file_latest_mapping(args, loaded_yaml, "json"),
                **build_meta_file_latest_mapping(args, loaded_yaml, "csv"),
                **build_docker_meta_file_latest_mapping(args, loaded_yaml),
                **build_bom_only_latest_mapping(args),
            }
        )
    )


def parse_arguments() -> Args:
    parser = ArgumentParser()

    parser.add_argument("--editions_file", required=True)
    parser.add_argument(
        "--skip_docker", action="store_true", default=False, help="Skip docker image check"
    )

    subparsers = parser.add_subparsers(required=True, dest="command")

    sub_assert_build_artifacts = subparsers.add_parser("assert_build_artifacts")
    sub_assert_build_artifacts.set_defaults(func=assert_build_artifacts)
    sub_assert_build_artifacts.add_argument("--version", required=True, default=False)
    sub_assert_build_artifacts.add_argument(
        "--use_case", required=False, default="release", choices=list(get_args(UseCase))
    )

    sub_print_bom_artifacts = subparsers.add_parser("dump_meta_artifacts_mapping")
    sub_print_bom_artifacts.set_defaults(func=dump_meta_artifacts_mapping)
    sub_print_bom_artifacts.add_argument("--version", required=True, default=False)
    sub_print_bom_artifacts.add_argument("--version_agnostic", action=BooleanOptionalAction)

    return parser.parse_args()


def main() -> None:
    args = parse_arguments()
    args.func(args, load_editions_file(args.editions_file))


if __name__ == "__main__":
    main()
