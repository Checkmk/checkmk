#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# ruff: noqa: T201  # It's OK for test/script helpers to print()

"""
Library with container registry focussed functionality
"""

import dataclasses
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from http import HTTPStatus
from os import environ
from pathlib import Path
from typing import NamedTuple, Self
from urllib.parse import urlparse

import docker
import requests

from cmk.ccc.version import BuildDate, ReleaseType, Version

sys.path.insert(0, Path(__file__).parent.parent.parent.parent.as_posix())
from tests.testlib.common.utils2 import (
    get_cmk_download_credentials as _get_cmk_download_credentials,
)

# FQIN -> Fully Qualified Image Name
# The format is: registryhost[:port]/repository/imagename[:tag]
type FQIN = str
type DockerTag = str


class Credentials(NamedTuple):
    username: str
    password: str


class DockerImage(NamedTuple):
    image_name: str
    tag: DockerTag

    def full_name(self) -> FQIN:
        return f"{self.image_name}:{self.tag}"

    @classmethod
    def from_str(cls, fqin: FQIN) -> Self:
        image_name, tag = fqin.rsplit(":", 1)
        return cls(image_name, tag)


@dataclass
class Registry:
    editions: Sequence[str]
    url: str = field(init=False)
    credentials: Credentials = field(init=False, repr=False)
    client: docker.DockerClient = field(init=False)
    image_exists: Callable[[DockerImage, str], bool] = field(init=False)
    get_image_tags: Callable[[str], Iterator[DockerTag]] = field(init=False)
    timeout: int | None = None

    def delete_image(self, image: DockerImage) -> None:
        tag = image.tag
        image_name = image.image_name
        headers = {}
        docker_auth = None

        if "hub.docker.com" in self.url:
            # https://stackoverflow.com/questions/44209644/how-do-i-delete-a-docker-image-from-docker-hub-via-command-line
            docker_hub_token = requests.post(
                f"{self.url}/v2/users/login/",
                json={"username": self.credentials.username, "password": self.credentials.password},
                headers={"Content-Type": "application/json"},
                timeout=30,
            ).json()["token"]
            headers = {
                "Content-type": "application/json",
                "Authorization": f"JWT {docker_hub_token}",
            }
            url = f"{self.url}/v2/repositories/{image_name}/tags/{tag}"
        else:
            docker_auth = self.credentials
            # https://wiki.lan.tribe29.com/books/how-to/page/release-withdraw-faq
            url = f"{self.url}/v2/{image_name}/manifests/{tag}"
            headers = {"Accept": "application/vnd.docker.distribution.manifest.v2+json"}
            print(f"Get digest of tag '{tag}' from '{url}'")
            response = requests.get(url, auth=docker_auth, headers=headers, timeout=30)
            if response.status_code != HTTPStatus.OK:
                raise RuntimeError(
                    f"Could not get digest of tag {tag} for image {image_name} with {url}: {response.status_code}"
                )
            digest = response.headers.get("Docker-Content-Digest")
            assert digest, "Did not receive Docker-Content-Digest. Headers: {response.headers}"
            print(f"Digest of tag {tag} of image {image_name}: {digest}")

            # Harbor removes the whole artifact, including all tags pointing to it.
            # https://int-registry.lan.checkmk.net/v2/ci-build-images/check-mk-cloud/manifests/<DIGEST>
            url = f"{self.url}/v2/{image_name}/manifests/{digest}"

        # German Angst starts here :P
        response = requests.delete(url, auth=docker_auth, headers=headers, timeout=30)

        print(f"Delete result for {image_name}:{tag}: {response.text}")

        if not response.ok:
            raise RuntimeError(
                f"Could not delete image tag {tag} of {image_name} with {url}: {response.status_code}"
            )

    def is_latest_image(self, image: DockerImage) -> bool:
        """
        Check if the given image is also known by a `latest` tag.

        This checks if the image has a version-specific latest tag (e.g. `1.2.3-latest`
        or `4.5.6-daily`) applied to it. If it is known as a latest version `True` will
        be returned.

        The tags come back from docker fully qualified (`checkmk/check-mk-pro:2.3.0-latest`),
        so a bare `latest` cannot be matched here. It does not have to be: `latest` is only
        ever applied together with a `<branch>-latest` tag.
        """
        assert image.tag, f"Expected image to have a tag, it has {image.tag!r}"

        for applied_tag in self.get_all_image_tags(image):
            if applied_tag.endswith(("-latest", "-daily")):
                sys.stderr.write(
                    f"The image {image.full_name()} is a latest of a specific version: {applied_tag}\n"
                )
                return True

        return False

    def get_all_image_tags(self, image: DockerImage) -> tuple[DockerTag, ...]:
        "Get all tags applied to an image"

        image_from_registry = self.client.images.pull(image.image_name, tag=image.tag)
        return tuple(image_from_registry.tags)

    def list_images(self, image_name: str) -> Iterator[DockerImage]:
        print(f"Getting all images for {image_name} on {self.url}")

        for tag in self.get_image_tags(image_name):
            yield DockerImage(image_name, tag)

    def _get_image_tags_docker_hub(self, image: str) -> Iterator[DockerTag]:
        """
        Get image tags for a specific image.

        The image has the format `namespace/image_name`.
        """
        session = requests.Session()
        session.auth = (self.credentials.username, self.credentials.password)

        namespace, image_name = image.split("/")
        # Current max for page_size is 100.
        # We use the maximimum to minimize requests to Dockerhub.
        next_url = (
            f"{self.url}/v2/namespaces/{namespace}/repositories/{image_name}/tags?page_size=100"
        )
        while next_url:
            response = session.get(
                next_url,
                timeout=30,
            )
            if not response.ok:
                sys.stderr.write(f"Request to {next_url} failed: {response.status_code}")
                break

            json_response = response.json()

            for tag in json_response["results"]:
                yield tag["name"]

            next_url = json_response.get("next")

    def _get_image_tags_internal(self, image: str) -> Iterator[DockerTag]:
        """
        Get image tags for a specific image.

        The image has the format `namespace/image_name`.
        """
        yield from self._get_existing_tags(f"{self.url}/v2/{image}/tags/list")

    def image_exists_docker_hub(self, image: DockerImage, _edition: str) -> bool:
        sys.stdout.write(f"Test if {image.full_name()} is available...")
        with suppress(docker.errors.NotFound):
            self.client.images.get_registry_data(image.full_name())
            sys.stdout.write(" OK\n")
            return True
        return False

    def image_exists_internal(self, image: DockerImage, _edition: str) -> bool:
        url = f"{self.url}/v2/{image.image_name}/tags/list"
        sys.stdout.write(f"Test if {image.tag} can be found in {url}...")
        exists = image.tag in self._get_existing_tags(url)
        if not exists:
            sys.stdout.write(" NO!\n")
            return False
        sys.stdout.write(" OK\n")
        return True

    def _get_existing_tags(self, url: str) -> list[DockerTag]:
        response = requests.get(
            url,
            auth=(self.credentials.username, self.credentials.password),
            timeout=30,
        )

        if not response.ok:
            raise RuntimeError(
                f"Failed to communicate with registry: HTTP status {response.status_code}"
                + (f"- {response.content.decode()}" if response.content else "")
            )

        tags: list[DockerTag] = response.json()["tags"]

        return tags

    def get_previous_release_tag(self, image: DockerImage, edition: str) -> str:
        """
        Given an image tag we try to find the tag of the previous release

        This will check for the existance of the tags and only return existing tags.

        Example:
        - 2.3.0p24 -> 2.3.0p23
        - 2.3.0-2024.02.26 -> 2.3.0-2024.02.25
        - 3.0.5 -> 3.0.4
        - 3.0.5-daily.20260226 -> 3.0.5-daily.20260225
        - 3.0.0-beta.3 -> 3.0.0-beta.2
        - 3.0.0-beta.3.daily.20260226 -> 3.0.0-beta.3.daily.20260225
        """

        current_version = Version.from_str(image.tag)
        if current_version.release.is_unspecified():
            raise ValueError(f"{image.tag} misses build information (e.g. p12, 2024.04.03, b4).")
        if current_version.semver is not None and (
            current_version.release.release_type,
            current_version.release.value,
        ) in ((ReleaseType.b, 1), (ReleaseType.p, 0)):
            # 3.0.0 follows the last beta, whose number is unknown here
            raise ValueError(
                f"{image.tag} is the first (beta) release of its branch,"
                " there is no previous one of the same kind."
            )

        def create_image(suffix: int | date) -> DockerImage:
            base = current_version.base
            semver = current_version.semver
            match suffix:
                case int() if semver is not None and current_version.release.release_type is (
                    ReleaseType.b
                ):
                    return DockerImage(
                        image.image_name,
                        str(dataclasses.replace(semver, prerelease=f"beta.{suffix}", build=None)),
                    )
                case int() if semver is not None:
                    return DockerImage(
                        image.image_name, str(dataclasses.replace(semver, patch=suffix, build=None))
                    )
                case int():
                    return DockerImage(
                        image.image_name,
                        f"{base}{current_version.release.release_type.name}{suffix}",
                    )
                case date() if semver is not None:
                    # keep the next release, e.g. "beta.3" of "beta.3.daily.20260226"
                    release_parts = (semver.prerelease or "").split(".")[:-2]
                    prerelease = ".".join([*release_parts, "daily", f"{suffix:%Y%m%d}"])
                    return DockerImage(
                        image.image_name,
                        str(dataclasses.replace(semver, prerelease=prerelease, build=None)),
                    )
                case date():
                    return DockerImage(image.image_name, f"{base}-{suffix:%Y.%m.%d}")

        def decrease_value(tag: int | date) -> int | date:
            match tag:
                case int():
                    return tag - 1
                case date():
                    return tag - timedelta(days=1)

        new_tag_value: int | date

        # Create a new version tag that is lower than the previous one we have.
        # Handling for dates and releases is similar, but with different startin points.
        if current_version.release.release_type == ReleaseType.daily:
            assert isinstance(current_version.release.value, BuildDate)

            initial_release_date = date(
                current_version.release.value.year,
                current_version.release.value.month,
                current_version.release.value.day,
            )
            new_tag_value = decrease_value(initial_release_date)
        else:  # Non-daily patch release
            assert isinstance(current_version.release.value, int)

            new_tag_value = decrease_value(current_version.release.value)

        new_image = create_image(new_tag_value)

        # Limit the amount of attempts to find a replacement tag
        retries = 10
        for _try_number in range(1, retries + 1):
            if self.image_exists(new_image, edition):
                return new_image.tag

            new_tag_value = decrease_value(new_tag_value)
            new_image = create_image(new_tag_value)

        raise RuntimeError(
            f"We have been unable to find an existing previous version for {image.tag} after {retries} attempts. Aborting."
        )

    def tag(self, source: FQIN, new_tag: DockerTag) -> None:
        "Create a tag for `source` with the tag given as `new_tag`"

        if not new_tag.strip():
            raise ValueError(f"Please supply a tag as the target version, not {new_tag.strip()!r}")

        # We want to make sure that we have the path to the registry included,
        # so that we have a proper FQIN. Not for Docker Hub: hub.docker.com is only its API,
        # its images are named without a registry host.
        registry_addr = urlparse(self.url).netloc
        if registry_addr != "hub.docker.com" and registry_addr not in source:
            source = f"{registry_addr}/{source}"

        source_docker_image = DockerImage.from_str(source)

        # The source image (e.g. the previous release) is usually not on this machine
        image = self.client.images.pull(source_docker_image.image_name, tag=source_docker_image.tag)
        image.tag(
            repository=source_docker_image.image_name,
            tag=new_tag,
        )
        # Reloading is required to have the new tag saved
        image.reload()

        # Push the changes to the registry
        resp = self.client.images.push(
            repository=source_docker_image.image_name,
            tag=new_tag,
            stream=True,
            decode=True,
        )
        for line in resp:
            print(line)
            if "error" in line:
                raise RuntimeError(
                    f"Could not push {source_docker_image.image_name}:{new_tag}: {line}"
                )

    def __post_init__(self) -> None:
        self.client = (
            docker.client.from_env(timeout=self.timeout)
            if self.timeout
            else docker.client.from_env()
        )
        self.credentials = get_credentials()

        # Since self.editions is a list, we have to match the complete list contents
        match self.editions:
            case ["community", "ultimate", "ultimatemt", "pro"]:
                self.url = "https://hub.docker.com/"
                self.image_exists = self.image_exists_docker_hub
                self.get_image_tags = self._get_image_tags_docker_hub
            case ["cloud"]:
                # Internal Harbor registry. Images live in the project
                # "ci-build-images", which has to be part of the image name.
                self.url = "https://int-registry.lan.checkmk.net"
                self.image_exists = self.image_exists_internal
                self.credentials = Credentials(
                    username=environ["HARBOR_USERNAME"],
                    password=environ["HARBOR_PASSWORD"],
                )
                self.get_image_tags = self._get_image_tags_internal
            case _:
                raise RuntimeError(f"Cannnot match editions to registry: {self.editions}")


def get_credentials() -> Credentials:
    return Credentials(*_get_cmk_download_credentials())


def get_default_registries() -> list[Registry]:
    return [
        Registry(
            editions=["community", "ultimate", "ultimatemt", "pro"],
        ),
        Registry(
            editions=["cloud"],
        ),
    ]


def edition_to_registry(edition: str, registries: list[Registry]) -> Registry:
    for registry in registries:
        if edition in registry.editions:
            return registry
    raise RuntimeError(f"Cannot determine registry for edition: {edition}!")
