#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

"""
Module for managing Checkmk Docker containers in integration tests.

This module provides utilities for:
- Preparing and cleaning Checkmk packages for Docker containers,
- Building and pulling Docker images with required configurations,
- Copying files and sending input to containers,
- Resolving Docker image aliases,
- Extracting container IPs.
- the CheckmkApp class for managing Checkmk application containers.
"""

import io
import logging
import os
import subprocess
import tarfile
from contextlib import suppress
from datetime import datetime, UTC
from pathlib import Path
from socket import SocketIO
from typing import Any, Final, Literal, Self, TypedDict

import docker.client
import docker.errors
import docker.models.containers
import docker.models.images
import requests

from cmk.crypto.password import Password
from tests.testlib.common.repo import repo_path
from tests.testlib.common.utils import wait_until
from tests.testlib.common.utils2 import is_cleanup_enabled
from tests.testlib.common.version import (
    CMKPackageInfo,
    edition_from_env,
    version_from_env,
)
from tests.testlib.system.edition_setup import edition_setup
from tests.testlib.system.openapi_session import (
    AgentReceiverApiSession,
    APIVersion,
    CMKOpenApiSession,
)
from tests.testlib.system.package_manager import ABCPackageManager

logger = logging.getLogger()

build_path = repo_path() / "docker_image"
image_prefix = "docker-tests"
DISTRO_CODENAME: Final = "resolute"  # ubuntu-26.04
cloud_config_root = Path("/tmp/cmk-docker-test/cse-config-volume")
IMAGE_BUILD_TIMEOUT_SECS = 30 * 60


def cleanup_old_packages() -> None:
    """Cleanup files created by _prepare_package during previous job executions"""
    for p in build_path.glob("*.deb"):
        logger.info("Cleaning up old package %s", p)
        p.unlink()


def copy_to_container(
    c: docker.models.containers.Container,
    source: str | Path,
    target: str | Path,
) -> bool:
    """Copy a source file to the target folder in the container."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w|") as tar, open(source, "rb") as f:
        info = tar.gettarinfo(fileobj=f)
        info.name = os.path.basename(source)
        tar.addfile(info, f)

    return bool(c.put_archive(Path(target).as_posix(), stream.getvalue()))


def get_container_ip(c: docker.models.containers.Container) -> str:
    """Return the primary IP address for a given container."""
    network_settings = c.attrs["NetworkSettings"]
    container_ip: str = network_settings.get(
        "IPAddress",
        next(
            (
                network_settings["Networks"][network].get("IPAddress")
                for network in network_settings.get("Networks", [])
            ),
            "127.0.0.1",
        ),
    )

    return container_ip


def send_to_container(c: docker.models.containers.Container, text: str) -> None:
    """Send text to the STDIN of a given container."""
    s = c.attach_socket(params={"stdin": 1, "stream": 1})

    if not isinstance(s, SocketIO):
        raise TypeError(f"Expected SocketIO, got {type(s)}")

    s.write(text.encode("utf-8"))
    s.close()


def image_name(package_info: CMKPackageInfo) -> str:
    return (
        "docker-tests/check-mk-"
        f"{package_info.edition.long}-{package_info.version.branch}-{package_info.version.version}"
    )


def package_name(package_info: CMKPackageInfo) -> str:
    """Return full name of a debian-based Checkmk package."""
    return (
        f"check-mk-{package_info.edition.long}-{package_info.version.version}_0"
        f".{DISTRO_CODENAME}_amd64.deb"
    )


def prepare_build() -> None:
    subprocess.run(["make", "needed-packages"], cwd=build_path, check=True)


def prepare_package(package_info: CMKPackageInfo) -> None:
    """On Jenkins copies a previously built package to the build path."""
    pkg_name = package_name(package_info)
    test_package_path = build_path / pkg_name
    if "WORKSPACE" not in os.environ:
        if test_package_path.exists():
            logger.info("Checkmk package already exists at %s!", test_package_path)
        else:
            # download CMK installation package for use in container
            # Always use the Docker image's distro, not the host distro
            ABCPackageManager.factory(DISTRO_CODENAME).download(target_folder=build_path)
        return

    source_package_path = Path(
        os.environ["WORKSPACE"],
        "downloaded_packages_for_docker_tests",
        package_info.version.version,
        pkg_name,
    )

    logger.info("Executed on CI: Preparing package %s", test_package_path)

    if (
        test_package_path.exists()
        and test_package_path.stat().st_mtime >= source_package_path.stat().st_mtime
    ):
        logger.info("File already exists - Fine")
        return

    cleanup_old_packages()

    logger.info("Copying from %s", source_package_path)
    test_package_path.write_bytes(source_package_path.read_bytes())


def pull_checkmk(
    client: docker.client.DockerClient,
    package_info: CMKPackageInfo,
) -> docker.models.images.Image:
    if not package_info.edition.is_community_edition():
        raise Exception("Can only fetch community edition at the moment")
    image_name = f"checkmk/check-mk-{package_info.edition.long}"
    logger.info("Downloading docker image: %s:%s", image_name, package_info.version.version)
    return client.images.pull(image_name, tag=package_info.version.version)


def resolve_image_alias(alias: str) -> str:
    """Resolves given "Docker image alias" using the common `resolve.py` and returns an image
    name which can be used with `docker run`
    >>> image = resolve_image_alias("IMAGE_CMK_BASE")
    >>> assert image and isinstance(image, str)
    """
    return subprocess.check_output(
        [os.path.join(repo_path(), "buildscripts/docker_image_aliases/resolve.py"), alias],
        text=True,
    ).split("\n", maxsplit=1)[0]


def _collect_docker_disk_diagnostics() -> str:
    """Collect disk usage diagnostics for Docker to help diagnose build timeouts."""

    def _run(cmd: list[str]) -> str:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
            return (result.stdout + result.stderr).strip()
        except Exception:
            logger.exception("Could not execute command - %s", subprocess.list2cmdline(cmd))
            return ""

    def _format_output(cmd: list[str], output: str) -> str:
        label = subprocess.list2cmdline(cmd)
        return f"= {label} ==================\n{output}\n= {label} =================="

    cmd_docker_df = ["docker", "system", "df"]
    parts = [_format_output(cmd_docker_df, _run(cmd_docker_df))]

    cmd_docker_info = ["docker", "info", "--format", r"{{ .DockerRootDir }}"]
    root_dir = _run(cmd_docker_info)

    df_path = root_dir if root_dir and Path(root_dir).exists() else "/"
    cmd_df = ["df", "-h", df_path]
    parts.append(_format_output(cmd_df, _run(cmd_df)))

    return "\n".join(parts)


def build_checkmk(
    client: docker.client.DockerClient,
    package_info: CMKPackageInfo,
    prepare_pkg: bool = True,
) -> docker.models.images.Image:
    """Builds (or reuses) and verifies a docker image for a given Checkmk version.

    Args:
        client (docker.client.DockerClient): the used docker client
        version (CMKVersion): the Checkmk version to build the image for
        prepare_pkg (bool, optional): Also pull CMK packages; see prepare_package. Defaults to True.

    Returns:
        docker.models.images.Image: the docker image
    """
    prepare_build()

    if prepare_pkg:
        prepare_package(package_info)

    logger.info("Building docker image (or reuse existing): %s", image_name(package_info))
    build_date = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    buildargs = {
        "CMK_VERSION": package_info.version.version,
        "CMK_EDITION": package_info.edition.long,
        "IMAGE_CMK_BASE": resolve_image_alias("IMAGE_CMK_BASE"),
        "BUILD_DATE": build_date,
    }
    try:
        # The Dockerfile needs BuildKit (RUN --mount), which docker-py does not support
        build = subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                # Make the image available to the docker client
                "--load",
                # Keep a single image manifest, without an attestation manifest
                "--provenance=false",
                "--progress=plain",
                *(f"--build-arg={key}={value}" for key, value in buildargs.items()),
                f"--tag={image_name(package_info)}",
                build_path.as_posix(),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=IMAGE_BUILD_TIMEOUT_SECS,
        )
    except subprocess.CalledProcessError as e:
        # Log the failure with traceback once, then dump the build log without repeating it.
        logger.exception("Failed to build the Checkmk Docker image")
        logger.error("= Build log ==================")  # noqa: TRY400
        for line in e.stderr.splitlines():
            logger.error(line)  # noqa: TRY400
        logger.error("= Build log ==================")  # noqa: TRY400
        raise
    except subprocess.TimeoutExpired as exc:
        # exc.stdout/stderr are always bytes in TimeoutExpired, regardless of text=True
        parts: list[str] = [_collect_docker_disk_diagnostics()]
        stdout = (exc.stdout or b"").decode(errors="replace").strip()
        if stdout:
            parts += [
                "= Build STDOUT (partial) ==================",
                stdout,
                "= Build STDOUT (partial) ==================",
            ]

        stderr = (exc.stderr or b"").decode(errors="replace").strip()
        if stderr:
            parts += [
                "= Build STDERR (partial) ==================",
                stderr,
                "= Build STDERR (partial) ==================",
            ]
        build_log = "\n".join(parts)
        logger.exception(
            "Could not build docker image within %s seconds\n%s",
            IMAGE_BUILD_TIMEOUT_SECS,
            build_log,
        )
        raise

    logger.info("(Set pytest log level to DEBUG (--log-cli-level=DEBUG) to see the build log)")

    for line in build.stderr.splitlines():
        logger.debug(line)

    logger.debug("= Build log ==================")

    image = client.images.get(image_name(package_info))

    logger.info("Built image: %s", image.short_id)
    attrs = image.attrs
    config = attrs["Config"]

    expected_labels = {
        "org.opencontainers.image.vendor": "Checkmk GmbH",
        "org.opencontainers.image.version": package_info.version.version,
        "maintainer": "feedback@checkmk.com",
        "org.opencontainers.image.description": "Checkmk is a leading tool for Infrastructure & Application Monitoring",
        "org.opencontainers.image.created": build_date,
        # Only CI builds pass a build number
        "com.checkmk.image.build-number": "",
        "org.opencontainers.image.source": "https://github.com/checkmk/checkmk",
        "org.opencontainers.image.title": "Checkmk",
        "org.opencontainers.image.url": "https://checkmk.com/",
    }

    expected_env = [
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "CMK_SITE_ID=cmk",
        "CMK_LIVESTATUS_TCP=",
        "CMK_PASSWORD=",
        "MAIL_RELAY_HOST=",
        "TZ=",
        "CMK_CONTAINERIZED=TRUE",
    ]

    expected = {
        "Labels": expected_labels,
        "Env": expected_env,
        "Entrypoint": ["/docker-entrypoint.sh"],
        "ExposedPorts": {"5000/tcp": {}, "6557/tcp": {}},
    }
    for key, value in expected.items():
        if config[key] != value:
            raise AssertionError(f"Image config {key!r} is {config[key]!r}, expected {value!r}")
    if "Healthcheck" not in config:
        raise AssertionError("Image config has no Healthcheck")
    # 2 from the Ubuntu 26.04 base image, 4 from our Dockerfile
    if (layers := len(attrs["RootFS"]["Layers"])) != 6:
        raise AssertionError(f"Image has {layers} layers, expected 6")

    return image


class CheckmkApp:
    """A Checkmk application docker container usable for testing.

    It encapsulates the lifecycle of a Checkmk application container,
    including site initialization, OpenAPI session setup, agent installation, and registration.

    The module supports both raw and SaaS editions of Checkmk.
    """

    def __init__(
        self,
        client: docker.client.DockerClient,
        package_info: CMKPackageInfo | None = None,
        is_update: bool = False,
        site_id: str = "cmk",
        name: str | None = None,
        hostname: str | None = None,
        environment: dict[str, str] | None = None,
        ports: dict[str, int | None | tuple[str, int] | list[int]] | None = None,
        volumes: list[str] | None = None,
        volumes_from: list[str] | None = None,
        password: str = "cmk",
    ):
        # docker container defaults
        self.username = "cmkadmin"
        self.password = password
        self.port = 5000
        self.agent_receiver_port = 8000
        self.api_version = APIVersion.V1
        self.api_user = "cmkapi"
        self.api_secret = Password.random(24).raw

        self.client = client
        self.name = name
        self.hostname = hostname
        self.site_id = site_id
        self.site_root = f"/omd/sites/{self.site_id}"
        self.package_info = package_info or CMKPackageInfo(version_from_env(), edition_from_env())
        self.environment = {"CMK_PASSWORD": self.password, "CMK_SITE_ID": self.site_id} | (
            environment or {}
        )
        self.is_update = is_update
        self.ports = ports
        _volumes = volumes or []
        if self.package_info.edition.is_cloud_edition():
            _volumes += self._get_cloud_volumes(cloud_config_root)
        self.volumes = _volumes if _volumes else None
        self.volumes_from = volumes_from

        self.container = self._setup()
        self.ip = get_container_ip(self.container)

        self.url = f"http://{self.ip}:{self.port}"

        # setup openapi session
        self.openapi = CMKOpenApiSession(
            host=self.ip,
            user=self.username,
            password=self.password,
            site_version=self.package_info.version,
            site_edition=self.package_info.edition,
            port=self.port,
            site=self.site_id,
            api_version=self.api_version,
        )
        self.openapi_agent_receiver = AgentReceiverApiSession(
            openapi_session=self.openapi,
        )
        self._create_automation_user()

    @property
    def logs(self) -> str:
        return self.container.logs().decode("utf-8")

    def _setup(self) -> docker.models.containers.Container:
        """Provide a readily configured Checkmk docker container."""

        try:
            if self.package_info.version.version == version_from_env().version:
                _image = build_checkmk(self.client, self.package_info)
            else:
                # In case the given version is not the current branch version, don't
                # try to build it. Download it instead!
                _image = pull_checkmk(self.client, self.package_info)
        except requests.exceptions.ConnectionError as e:
            raise Exception(
                "Failed to access docker socket (Permission denied). You need to be member of the"
                ' docker group to get access to the socket (e.g. use "make -C docker_image setup")'
                " to fix this, then restart your computer and try again."
            ) from e

        edition_setup(self.package_info.edition).prepare_host(cloud_config_root)

        try:
            if self.name is None:
                raise docker.errors.NullResource("No container name specified")

            c = self.client.containers.get(self.name)
            if os.getenv("REUSE") == "1":
                logger.info("Reusing existing container %s", c.short_id)
                c.start()
                c.exec_run(["omd", "start"], user=self.site_id)
            else:
                logger.info("Removing existing container %s", c.short_id)
                c.remove(force=True)
                self._remove_volumes()
                raise docker.errors.NotFound(self.name)
        except docker.errors.NotFound, docker.errors.NullResource:

            class RunContainersKwargs(TypedDict, total=False):
                name: str
                hostname: str
                environment: dict[str, str]
                ports: dict[str, int | None | tuple[str, int] | list[int]]
                volumes: list[str]
                volumes_from: list[str]

            kwargs = RunContainersKwargs(environment=self.environment)

            if self.name is not None:
                kwargs["name"] = self.name

            if self.hostname is not None:
                kwargs["hostname"] = self.hostname

            if self.ports is not None:
                kwargs["ports"] = self.ports

            if self.volumes is not None:
                kwargs["volumes"] = self.volumes

            if self.volumes_from is not None:
                kwargs["volumes_from"] = self.volumes_from

            try:
                c = self.client.containers.run(image=_image, detach=True, **kwargs)
            except Exception as e:
                raise Exception(f"Failed to start container from image {_image.short_id}!") from e
            logger.info("Starting container %s from image %s", c.short_id, _image.short_id)

            try:
                self.site_id = self.environment.get("CMK_SITE_ID", self.site_id)
                wait_until(lambda: "### CONTAINER STARTED" in c.logs().decode("utf-8"), timeout=120)
                output = c.logs().decode("utf-8")

                for marker in ("Created new site", "cmkadmin with password:"):
                    if (marker in output) == self.is_update:
                        raise AssertionError(
                            f"{marker!r} {'found' if self.is_update else 'missing'} in the log of "
                            f"{'an update' if self.is_update else 'a fresh start'}:\n{output}"
                        )
                if "STARTING SITE" not in output:
                    raise AssertionError(f"'STARTING SITE' missing in the log:\n{output}")
            except TimeoutError:
                logger.exception(
                    "TIMEOUT while starting Checkmk. Log output: %s", c.logs().decode("utf-8")
                )
                raise

        status_rc, status_output = c.exec_run(["omd", "status"], user=self.site_id)
        assert isinstance(status_output, bytes)  # stream/socket/demux not used above
        if status_rc != 0:
            raise RuntimeError(f"Status is {status_rc}. Output: {status_output.decode('utf-8')}")

        # reload() to make sure all attributes are set (e.g. NetworkSettings)
        c.reload()

        self.ports = {
            str(port): c.attrs["NetworkSettings"]["Ports"][str(port)][0]["HostPort"]
            for port in self.ports or []
        }

        logger.debug(c.logs().decode("utf-8"))

        # TODO: add Checkmk Cloud auth provider setup

        return c

    def _teardown(self) -> None:
        if is_cleanup_enabled():
            self.container.stop()
            self.container.remove(force=True)
            self._remove_volumes()

    @staticmethod
    def _get_cloud_volumes(config_root: Path) -> list[str]:
        cloud_config_dir = Path("etc/cse")
        cloud_config_on_local_machine = config_root / cloud_config_dir
        cloud_config_on_container = Path("/") / cloud_config_dir
        return [f"{cloud_config_on_local_machine}:{cloud_config_on_container}:ro"]

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc_value: BaseException | None, traceback: Any
    ) -> None:
        self._teardown()

    def _create_automation_user(self) -> None:
        if self.openapi.users.get(self.api_user):
            logger.info("Dropping existing test-user: '%s'", self.api_user)
            self.openapi.users.delete(self.api_user)
        logger.info("Creating automation user: '%s'.", self.api_user)
        self.openapi.users.create(
            username=self.api_user,
            fullname="Automation user for tests",
            password=self.api_secret,
            email="automation@localhost",
            contactgroups=[],
            roles=["admin"],
            is_automation_user=True,
        )
        self.openapi.changes.activate_and_wait_for_completion()
        self.openapi.set_authentication_header(user=self.api_user, password=self.api_secret)

    def _remove_volumes(self) -> None:
        volume_ids = [_.split(":")[0] for _ in self.volumes or []]
        exceptions: list[type[docker.errors.APIError]] = [docker.errors.NotFound]
        if self.is_update:
            exceptions.append(docker.errors.APIError)
        with suppress(*exceptions):
            for volume_id in volume_ids:
                self.client.volumes.get(volume_id).remove(force=True)

    def install_agent(
        self, app: docker.models.containers.Container, agent_type: Literal["rpm", "deb"] = "deb"
    ) -> None:
        """Download an agent from Checkmk container and install it into an application container."""
        agent_os = "linux"
        os_type = f"{agent_os}_{agent_type}"
        agent_path = f"/tmp/check_mk_agent.{agent_type}"

        logger.info('Downloading Checkmk agent "%s"...', agent_path)
        with open(agent_path, "wb") as agent_file:
            agent_file.write(
                self.openapi.get(
                    "/domain-types/agent/actions/download/invoke",
                    params={"os_type": os_type},
                    headers={"Accept": "application/octet-stream"},
                ).content
            )

        logger.info('Installing Checkmk agent "%s"...', agent_path)
        if not copy_to_container(app, agent_path, "/"):
            raise RuntimeError(f"Failed to copy {agent_path} into the container")
        install_agent_rc, install_agent_output = app.exec_run(
            f"{'rpm' if agent_type == 'rpm' else 'dpkg'} --install '/{os.path.basename(agent_path)}'",
            user="root",
        )
        assert isinstance(install_agent_output, bytes)  # stream/socket/demux not used above
        if install_agent_rc != 0:
            raise RuntimeError(
                f"Error during agent installation: {install_agent_output.decode('utf-8')}"
            )

    def register_agent(self, app: docker.models.containers.Container, hostname: str) -> None:
        """Register an agent in an application container with a site."""
        cmd = [
            "/usr/bin/cmk-agent-ctl",
            "register",
            "--server",
            f"{self.ip}:{self.agent_receiver_port}",
            "--site",
            self.site_id,
            "--user",
            self.api_user,
            "--password",
            self.api_secret,
            "--hostname",
            hostname,
            "--trust-cert",
        ]
        logger.info("Running command: %s", " ".join(cmd))
        register_agent_rc, register_agent_output = app.exec_run(
            cmd,
            user="root",
        )
        assert isinstance(register_agent_output, bytes)  # stream/socket/demux not used above
        if register_agent_rc != 0:
            raise RuntimeError(f"Error registering agent: {register_agent_output.decode('utf-8')}")
