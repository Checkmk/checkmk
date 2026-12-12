#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import argparse
import gzip
import importlib
import io
import logging
import os
import shutil
import sys
import tarfile
from collections.abc import Iterator, Sequence
from datetime import datetime, UTC
from pathlib import Path
from types import ModuleType

import docker
import docker.errors
import pytest


class _FakeImage:
    def __init__(self, tags: list[str], labels: dict[str, str] | None = None) -> None:
        self.tags = tags
        self.labels = labels or {}

    def tag(self, repository: str, tag: str) -> bool:
        self.tags.append(f"{repository}:{tag}")
        return True

    def reload(self) -> None:
        pass

    def save(self, named: str | bool = False) -> Iterator[bytes]:
        yield f"image {named}".encode()


class _FakeImages:
    def __init__(self) -> None:
        self.images: list[_FakeImage] = []
        self.pushed: list[str] = []
        self.push_errors: set[str] = set()
        self.removed: list[str] = []
        self.loaded: list[bytes] = []

    def add(self, *tags: str, labels: dict[str, str] | None = None) -> _FakeImage:
        image = _FakeImage(list(tags), labels)
        self.images.append(image)
        return image

    def get(self, name: str) -> _FakeImage:
        for image in self.images:
            if name in image.tags:
                return image
        raise docker.errors.ImageNotFound(f"{name} not found")

    def push(self, repository: str, tag: str, **_kwargs: object) -> Iterator[dict[str, str]]:
        full_name = f"{repository}:{tag}"
        self.pushed.append(full_name)
        yield {"status": "Pushing"}
        if full_name in self.push_errors:
            yield {"error": "denied"}

    def load(self, data: bytes) -> list[_FakeImage]:
        self.loaded.append(data)
        return [self.add()]

    def remove(self, image: str) -> None:
        self.removed.append(image)


class _FakeDockerClient:
    def __init__(self) -> None:
        self.images = _FakeImages()
        self.logins: list[tuple[str, str]] = []

    def login(self, registry: str, username: str, **_kwargs: object) -> None:
        self.logins.append((registry, username))

    def info(self) -> dict[str, str]:
        return {"ServerVersion": "fake"}


@pytest.fixture(name="docker_client")
def fixture_docker_client(monkeypatch: pytest.MonkeyPatch) -> _FakeDockerClient:
    client = _FakeDockerClient()
    monkeypatch.setattr(docker, "from_env", lambda **_kwargs: client)
    return client


@pytest.fixture(name="docker_cli")
def fixture_docker_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for the docker CLI on PATH that records its arguments, one per line.
    It exits with $FAKE_DOCKER_EXIT_CODE (default 0). "docker run" lists two packages and
    records its arguments in docker-run-calls."""
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    calls = tmp_path / "docker-calls"
    run_calls = tmp_path / "docker-run-calls"
    script = bin_path / "docker"
    script.write_text(
        f'#!/bin/sh\nif [ "$1" = run ]; then printf "%s\\n" "$@" > "{run_calls}"; '
        'printf "libc6 2.39-0ubuntu8.4\\nopenssl 3.0.13-0ubuntu3.5\\n"; exit 0; fi\n'
        f'printf "%s\\n" "$@" > "{calls}"\necho "#1 DONE" >&2\n'
        'exit "${FAKE_DOCKER_EXIT_CODE:-0}"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_path}{os.pathsep}{os.environ['PATH']}")
    return calls


@pytest.fixture(name="script")
def fixture_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker_client: _FakeDockerClient
) -> ModuleType:
    """The script connects to docker and creates its work dir on import, so it is loaded
    per test with the fake client in place and a fresh working directory."""
    monkeypatch.chdir(tmp_path)
    # The module has side effects on import, hence local.
    from buildscripts.scripts import (  # ruff: ignore[import-outside-top-level]
        build_cmk_container,
    )

    module = importlib.reload(build_cmk_container)
    assert module.docker_client is docker_client
    return module


BUILD_DATE = "2026-11-16T10:00:00Z"


def _args(**overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "edition": "pro",
        "branch": "2.4.0",
        "version": "2.4.0p1",
        "set_latest_tag": False,
        "set_branch_latest_tag": False,
        "no_cache": False,
        "image_cmk_base": "base-image:1",
        "build_number": None,
        "push_tag": None,
        "verbose": 0,
    }
    return argparse.Namespace(**{**defaults, **overrides})


def test_run_cmd_returns_completed_process(script: ModuleType) -> None:
    assert script.run_cmd(["echo", "hello"]).stdout == "hello\n"


def test_run_cmd_raises_on_failure(script: ModuleType) -> None:
    with pytest.raises(Exception, match="Failed to execute command 'false'"):
        script.run_cmd(["false"])


def test_run_cmd_can_tolerate_failure(script: ModuleType) -> None:
    assert script.run_cmd(["false"], raise_exception=False).returncode == 1


def test_needed_packages_collects_os_packages_lines(script: ModuleType, tmp_path: Path) -> None:
    mk_file = tmp_path / "distro.mk"
    mk_file.write_text(
        "DISTRO_CODE = resolute\nOS_PACKAGES += libcap2 # capabilities\nOS_PACKAGES += curl\n"
    )

    script.needed_packages(str(mk_file), str(tmp_path / "needed"))

    assert (tmp_path / "needed").read_text() == "libcap2 curl"


def test_tagging_adds_versioned_and_daily_tags(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    image = docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.docker_tag(_args(), "2.4.0p1", "int-registry.lan.checkmk.net", "ci-build-images")

    assert image.tags == [
        "checkmk/check-mk-pro:2.4.0p1",
        "int-registry.lan.checkmk.net/ci-build-images/check-mk-pro:2.4.0p1",
        "int-registry.lan.checkmk.net/ci-build-images/check-mk-pro:2.4.0-daily",
    ]


def test_tagging_can_mark_branch_latest_and_latest(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    image = docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.docker_tag(
        _args(set_branch_latest_tag=True, set_latest_tag=True), "2.4.0p1", "", "checkmk", "2.4.0p1"
    )

    assert image.tags[1:] == [
        "checkmk/check-mk-pro:2.4.0p1",
        "checkmk/check-mk-pro:2.4.0-latest",
        "checkmk/check-mk-pro:latest",
    ]


@pytest.fixture(name="registry_env")
def fixture_registry_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOCKER_USERNAME", "hub-user")
    monkeypatch.setenv("DOCKER_PASSPHRASE", "hub-secret")
    monkeypatch.setenv("HARBOR_USERNAME", "harbor-user")
    monkeypatch.setenv("HARBOR_PASSWORD", "harbor-secret")


@pytest.mark.usefixtures("registry_env")
def test_push_logs_in_and_pushes_version_and_daily_tags(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.docker_push(
        _args(),
        "2.4.0p1",
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert docker_client.logins == [("", "hub-user")]
    assert docker_client.images.pushed == [
        "checkmk/check-mk-pro:2.4.0p1",
        "checkmk/check-mk-pro:2.4.0-daily",
    ]


@pytest.mark.usefixtures("registry_env")
def test_push_of_release_candidate_retags_without_rc_suffix(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    image = docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.docker_push(
        _args(set_latest_tag=True, set_branch_latest_tag=True),
        "2.4.0p1-rc2",
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert "checkmk/check-mk-pro:2.4.0-latest" in image.tags
    assert docker_client.images.pushed == [
        "checkmk/check-mk-pro:2.4.0p1",
        "checkmk/check-mk-pro:2.4.0-latest",
        "checkmk/check-mk-pro:latest",
    ]


@pytest.mark.parametrize(
    "version, rc_version",
    [
        pytest.param("3.0.1", "3.0.1-rc.2", id="release"),
        pytest.param("3.0.0-beta.1", "3.0.0-beta.1.rc.2", id="beta release"),
    ],
)
@pytest.mark.usefixtures("registry_env")
def test_push_of_semver_release_candidate_retags_without_rc_suffix(
    script: ModuleType, docker_client: _FakeDockerClient, version: str, rc_version: str
) -> None:
    docker_client.images.add(f"checkmk/check-mk-pro:{version}")

    script.docker_push(
        _args(branch="3.0", version=version, set_branch_latest_tag=True),
        rc_version,
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert docker_client.images.pushed == [
        f"checkmk/check-mk-pro:{version}",
        "checkmk/check-mk-pro:3.0-latest",
    ]


@pytest.mark.usefixtures("registry_env")
def test_push_error_is_raised(script: ModuleType, docker_client: _FakeDockerClient) -> None:
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")
    docker_client.images.push_errors.add("checkmk/check-mk-pro:2.4.0p1")

    with pytest.raises(ValueError, match="Some error occurred during upload"):
        script.docker_push(
            _args(),
            "2.4.0p1",
            script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
        )


def test_load_imports_tarball_and_tags_it(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    with gzip.open(Path(script.tmp_path) / "check-mk-pro-docker-2.4.0p1.tar.gz", "wb") as tarball:
        tarball.write(b"image bytes")

    script.docker_load(_args(), "2.4.0p1", "registry:4000", "")

    assert docker_client.images.loaded == [b"image bytes"]
    assert docker_client.images.images[-1].tags == ["registry:4000/check-mk-pro:2.4.0p1"]


def test_local_image_check_reports_presence(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    assert script.check_for_local_image(_args(), "2.4.0p1", "", "checkmk")
    assert not script.check_for_local_image(_args(), "2.4.0p2", "", "checkmk")


def test_build_runs_buildkit_without_cache_and_attestations(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.build_tar_gz(_args(no_cache=True), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert docker_cli.read_text().splitlines() == [
        "buildx",
        "build",
        "--load",
        "--provenance=false",
        "--progress=plain",
        "--no-cache",
        "--build-arg=CMK_VERSION=2.4.0p1",
        "--build-arg=CMK_EDITION=pro",
        "--build-arg=IMAGE_CMK_BASE=base-image:1",
        f"--build-arg=BUILD_DATE={BUILD_DATE}",
        "--tag=checkmk/check-mk-pro:2.4.0p1",
        str(docker_path),
    ]


def test_build_uses_the_cache_by_default(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.build_tar_gz(_args(), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert "--no-cache" not in docker_cli.read_text().splitlines()


@pytest.mark.usefixtures("docker_cli")
def test_build_log_is_logged(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")
    caplog.set_level(logging.DEBUG)

    script.build_tar_gz(_args(), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert "#1 DONE" in caplog.messages


@pytest.mark.usefixtures("docker_cli")
def test_build_writes_image_tarball(
    script: ModuleType, docker_client: _FakeDockerClient, tmp_path: Path
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.build_tar_gz(_args(), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    with gzip.open(docker_path / "check-mk-pro-docker-2.4.0p1.tar.gz") as tarball:
        assert tarball.read() == b"image checkmk/check-mk-pro:2.4.0p1"


@pytest.mark.usefixtures("docker_cli")
def test_build_failure_is_raised_before_writing_a_tarball(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    monkeypatch.setenv("FAKE_DOCKER_EXIT_CODE", "1")

    with pytest.raises(Exception, match="Failed to execute command 'docker buildx build"):
        script.build_tar_gz(_args(), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert not (docker_path / "check-mk-pro-docker-2.4.0p1.tar.gz").exists()


@pytest.mark.usefixtures("docker_cli")
def test_build_of_release_candidate_saves_under_release_tag(
    script: ModuleType, docker_client: _FakeDockerClient, tmp_path: Path
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1-rc2")

    script.build_tar_gz(_args(), "2.4.0p1-rc2", str(docker_path), "checkmk", BUILD_DATE)

    with gzip.open(docker_path / "check-mk-pro-docker-2.4.0p1.tar.gz") as tarball:
        assert tarball.read() == b"image checkmk/check-mk-pro:2.4.0p1"
    assert docker_client.images.removed == ["checkmk/check-mk-pro:2.4.0p1"]


def _write_source_artifacts(source_path: Path, architecture: str) -> None:
    source_path.mkdir()
    with tarfile.open(source_path / "check-mk-pro-2.4.0p1.tar.gz", "w:gz") as archive:
        dockerfile = tarfile.TarInfo("check-mk-pro-2.4.0p1/docker_image/Dockerfile")
        content = b"FROM scratch\n"
        dockerfile.size = len(content)
        archive.addfile(dockerfile, io.BytesIO(content))
    (source_path / f"check-mk-pro-2.4.0p1_0.resolute_{architecture}.deb").write_bytes(b"deb")


@pytest.mark.usefixtures("docker_cli")
def test_build_image_prepares_context_and_tags_result(
    script: ModuleType, docker_client: _FakeDockerClient, tmp_path: Path
) -> None:
    if shutil.which("dpkg") is None:
        pytest.skip("build_image determines the architecture via dpkg")
    architecture = script.run_cmd(["dpkg", "--print-architecture"]).stdout.strip()
    source_path = tmp_path / "download"
    _write_source_artifacts(source_path, architecture)
    (tmp_path / "omd/distros").mkdir(parents=True)
    (tmp_path / "omd/distros/UBUNTU_26.04.mk").write_text("OS_PACKAGES += libcap2\n")
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.build_image(_args(source_path=str(source_path)), "", "checkmk", "2.4.0p1")

    assert (source_path / "check-mk-pro-docker-2.4.0p1.tar.gz").exists()
    docker_path = Path(script.tmp_path) / "check-mk-pro-2.4.0p1/docker_image"
    assert (docker_path / "needed-packages").read_text() == "libcap2"
    assert (docker_path / f"check-mk-pro-2.4.0p1_0.resolute_{architecture}.deb").exists()
    assert docker_client.images.images[-1].tags[-1] == "checkmk/check-mk-pro:2.4.0-daily"


def _run_main(script: ModuleType, argv: Sequence[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["build_cmk_container.py", *argv])
    script.main()


def test_main_check_local_passes_for_present_image(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    docker_client.images.add("int-registry.lan.checkmk.net/ci-build-images/check-mk-cloud:2.4.0p1")

    _run_main(
        script,
        [
            "--branch=2.4.0",
            "--edition=cloud",
            "--version=2.4.0p1",
            "--version_rc_aware=2.4.0p1-rc1",
            f"--source_path={tmp_path}/2.4.0p1-rc1",
            "--action=check_local",
            "-vvv",
        ],
        monkeypatch,
    )

    assert (
        "int-registry.lan.checkmk.net/ci-build-images/check-mk-cloud:2.4.0p1 locally available"
        in caplog.text
    )
    assert docker_client.images.loaded == []
    assert docker_client.images.pushed == []


def test_main_check_local_fails_for_missing_image(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="Image not found locally"):
        _run_main(
            script,
            [
                "--branch=2.4.0",
                "--edition=pro",
                "--version=2.4.0p1",
                "--version_rc_aware=2.4.0p1",
                f"--source_path={tmp_path}/2.4.0p1",
                "--action=check_local",
            ],
            monkeypatch,
        )


def test_main_load_requires_release_key_when_image_is_missing(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RELEASE_KEY", raising=False)

    with pytest.raises(SystemExit, match="RELEASE_KEY not found"):
        _run_main(
            script,
            [
                "--branch=2.4.0",
                "--edition=ultimate",
                "--version=2.4.0p1",
                "--version_rc_aware=2.4.0p1",
                f"--source_path={tmp_path}/2.4.0p1",
                "--action=load",
            ],
            monkeypatch,
        )


def test_main_load_skips_download_for_present_image(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    _run_main(
        script,
        [
            "--branch=2.4.0",
            "--edition=pro",
            "--version=2.4.0p1",
            "--version_rc_aware=2.4.0p1",
            f"--source_path={tmp_path}/2.4.0p1",
            "--action=load",
        ],
        monkeypatch,
    )

    assert docker_client.images.loaded == []


@pytest.mark.usefixtures("registry_env")
def test_main_push_of_ultimate_targets_both_registries(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The build tagged the image for both registries
    docker_client.images.add(
        "checkmk/check-mk-ultimate:2.4.0p1",
        "int-registry.lan.checkmk.net/ci-build-images/check-mk-ultimate:2.4.0p1",
    )

    _run_main(
        script,
        [
            "--branch=2.4.0",
            "--edition=ultimate",
            "--version=2.4.0p1",
            f"--source_path={tmp_path}/2.4.0p1+meta",
            "--action=push",
            "--set_latest_tag=yes",
        ],
        monkeypatch,
    )

    assert [registry for registry, _user in docker_client.logins] == [
        "",
        "int-registry.lan.checkmk.net",
    ]
    assert (
        "int-registry.lan.checkmk.net/ci-build-images/check-mk-ultimate:latest"
        in docker_client.images.pushed
    )


def test_cleanup_removes_the_working_directory(script: ModuleType) -> None:
    assert Path(script.tmp_path).exists()

    script.cleanup()

    assert not Path(script.tmp_path).exists()


@pytest.mark.usefixtures("docker_cli")
def test_build_logs_installed_packages(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")
    caplog.set_level(logging.INFO, logger=script.LOG.name)

    script.build_tar_gz(_args(), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert "libc6 2.39-0ubuntu8.4" in caplog.messages
    assert "openssl 3.0.13-0ubuntu3.5" in caplog.messages
    run_call = (tmp_path / "docker-run-calls").read_text().splitlines()
    assert "checkmk/check-mk-pro:2.4.0p1" in run_call
    assert "--entrypoint=dpkg-query" in run_call


def test_build_passes_the_build_number(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    docker_path = tmp_path / "docker_image"
    docker_path.mkdir()
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1")

    script.build_tar_gz(_args(build_number=17), "2.4.0p1", str(docker_path), "checkmk", BUILD_DATE)

    assert "--build-arg=BUILD_NUMBER=17" in docker_cli.read_text().splitlines()


def _write_release_sources(source_path: Path, architecture: str, edition: str = "pro") -> None:
    """Source tarball and package of a release, with the build inputs of that release"""
    source_path.mkdir()
    files = {
        "docker_image/Dockerfile": b"FROM scratch\n",
        "omd/distros/UBUNTU_26.04.mk": b"OS_PACKAGES += from-release\n",
        "buildscripts/docker_image_aliases/resolve.py": b"print('release-base:7')\n",
    }
    with tarfile.open(source_path / f"check-mk-{edition}-2.4.0p1.tar.gz", "w:gz") as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(f"check-mk-{edition}-2.4.0p1/{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    (source_path / f"check-mk-{edition}-2.4.0p1_0.resolute_{architecture}.deb").write_bytes(b"deb")


def test_rebuild_uses_release_tarball_inputs(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    if shutil.which("dpkg") is None:
        pytest.skip("build_image determines the architecture via dpkg")
    architecture = script.run_cmd(["dpkg", "--print-architecture"]).stdout.strip()
    source_path = tmp_path / "download"
    _write_release_sources(source_path, architecture)
    # The build inputs of the branch must not be used
    (tmp_path / "omd/distros").mkdir(parents=True)
    (tmp_path / "omd/distros/UBUNTU_26.04.mk").write_text("OS_PACKAGES += from-branch\n")
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1_20261215.17")

    script.build_image(
        _args(source_path=str(source_path), image_cmk_base=None, no_cache=True),
        "",
        "checkmk",
        "2.4.0p1_20261215.17",
        rebuild=True,
    )

    docker_path = Path(script.tmp_path) / "check-mk-pro-2.4.0p1/docker_image"
    assert (docker_path / "needed-packages").read_text() == "from-release"
    build_call = docker_cli.read_text().splitlines()
    assert "--build-arg=IMAGE_CMK_BASE=release-base:7" in build_call
    assert "--no-cache" in build_call
    assert "--tag=checkmk/check-mk-pro:2.4.0p1_20261215.17" in build_call
    assert build_call[-1] == str(docker_path)


def test_rebuild_tarball_name(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    if shutil.which("dpkg") is None:
        pytest.skip("build_image determines the architecture via dpkg")
    del docker_cli
    architecture = script.run_cmd(["dpkg", "--print-architecture"]).stdout.strip()
    source_path = tmp_path / "download"
    _write_release_sources(source_path, architecture)
    docker_client.images.add("checkmk/check-mk-pro:2.4.0p1_20261215.17")

    script.build_image(
        _args(source_path=str(source_path), image_cmk_base=None, no_cache=True),
        "",
        "checkmk",
        "2.4.0p1_20261215.17",
        rebuild=True,
    )

    assert (source_path / "check-mk-pro-docker-2.4.0p1_20261215.17.tar.gz").exists()
    assert not (source_path / "check-mk-pro-docker-2.4.0p1.tar.gz").exists()
    assert "checkmk/check-mk-pro:2.4.0-daily" not in docker_client.images.images[-1].tags


@pytest.mark.usefixtures("registry_env")
def test_release_push_adds_build_tag_zero(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    docker_client.images.add(
        "checkmk/check-mk-pro:2.5.0p23",
        labels={
            "org.opencontainers.image.created": "2026-12-15T10:00:00Z",
            "com.checkmk.image.build-number": "17",
        },
    )

    script.docker_push(
        _args(branch="2.5.0", version="2.5.0p23", set_branch_latest_tag=True),
        "2.5.0p23",
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert docker_client.images.pushed == [
        "checkmk/check-mk-pro:2.5.0p23",
        "checkmk/check-mk-pro:2.5.0p23_20261215.0",
        "checkmk/check-mk-pro:2.5.0-latest",
    ]


@pytest.mark.usefixtures("registry_env")
def test_daily_push_adds_no_suffixed_tag(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    docker_client.images.add(
        "checkmk/check-mk-pro:3.0.2-daily.20261215",
        labels={
            "org.opencontainers.image.created": "2026-12-15T10:00:00Z",
            "com.checkmk.image.build-number": "17",
        },
    )

    script.docker_push(
        _args(branch="master", version="3.0.2-daily.20261215"),
        "3.0.2-daily.20261215",
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert docker_client.images.pushed == [
        "checkmk/check-mk-pro:3.0.2-daily.20261215",
        "checkmk/check-mk-pro:master-daily",
    ]


@pytest.mark.usefixtures("registry_env")
def test_release_push_without_label_unchanged(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    docker_client.images.add(
        "checkmk/check-mk-pro:2.5.0p23",
        labels={
            "org.opencontainers.image.created": "2026-12-15T10:00:00Z",
            "com.checkmk.image.build-number": "",
        },
    )

    script.docker_push(
        _args(branch="2.5.0", version="2.5.0p23", set_branch_latest_tag=True),
        "2.5.0p23",
        script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE"),
    )

    assert docker_client.images.pushed == [
        "checkmk/check-mk-pro:2.5.0p23",
        "checkmk/check-mk-pro:2.5.0-latest",
    ]


@pytest.mark.usefixtures("registry_env")
def test_rebuild_push_moves_branch_latest_only_when_set(
    script: ModuleType, docker_client: _FakeDockerClient
) -> None:
    published = docker_client.images.add("checkmk/check-mk-pro:2.5.0-latest")
    rebuilt = docker_client.images.add("checkmk/check-mk-pro:2.5.0p23_20261215.17")
    registry = script.RegistryConfig("", "checkmk", "DOCKER_USERNAME", "DOCKER_PASSPHRASE")

    script.docker_push(
        _args(branch="2.5.0", version="2.5.0p23", push_tag="2.5.0p23_20261215.17"),
        "2.5.0p23_20261215.17",
        registry,
    )
    assert docker_client.images.pushed == ["checkmk/check-mk-pro:2.5.0p23_20261215.17"]

    script.docker_push(
        _args(
            branch="2.5.0",
            version="2.5.0p23",
            push_tag="2.5.0p23_20261215.17",
            set_branch_latest_tag=True,
        ),
        "2.5.0p23_20261215.17",
        registry,
    )
    assert docker_client.images.pushed[1:] == [
        "checkmk/check-mk-pro:2.5.0p23_20261215.17",
        "checkmk/check-mk-pro:2.5.0-latest",
    ]
    # The pushed moving tag is the rebuilt image, not the one pulled for the comparison
    assert "checkmk/check-mk-pro:2.5.0-latest" in rebuilt.tags
    assert "checkmk/check-mk-pro:2.5.0p23" not in docker_client.images.pushed
    del published


@pytest.mark.usefixtures("registry_env")
def test_main_push_uses_push_tag(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker_client.images.add("checkmk/check-mk-pro:2.5.0p23_20261215.17")

    _run_main(
        script,
        [
            "--branch=2.5.0",
            "--edition=pro",
            "--version=2.5.0p23",
            f"--source_path={tmp_path}/2.5.0p23",
            "--action=push",
            "--push_tag=2.5.0p23_20261215.17",
        ],
        monkeypatch,
    )

    assert docker_client.images.pushed == ["checkmk/check-mk-pro:2.5.0p23_20261215.17"]


def test_help_lists_the_rebuild_options(
    script: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        _run_main(script, ["--help"], monkeypatch)

    help_text = capsys.readouterr().out
    assert "--build_number" in help_text
    assert "--push_tag" in help_text


def test_main_rebuild_requires_build_number(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit):
        _run_main(
            script,
            [
                "--branch=2.5.0",
                "--edition=pro",
                "--version=2.5.0p23",
                f"--source_path={tmp_path}/2.5.0p23",
                "--action=rebuild",
            ],
            monkeypatch,
        )


def test_main_rebuild_rejects_build_number_zero(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Build number 0 is the tag of the release build
    with pytest.raises(SystemExit):
        _run_main(
            script,
            [
                "--branch=2.5.0",
                "--edition=pro",
                "--version=2.5.0p23",
                f"--source_path={tmp_path}/2.5.0p23",
                "--action=rebuild",
                "--build_number=0",
            ],
            monkeypatch,
        )


def test_main_rebuild_builds_once_without_cache_for_all_registries(
    script: ModuleType,
    docker_client: _FakeDockerClient,
    docker_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if shutil.which("dpkg") is None:
        pytest.skip("build_image determines the architecture via dpkg")
    architecture = script.run_cmd(["dpkg", "--print-architecture"]).stdout.strip()
    source_path = tmp_path / "2.4.0p1-rc1"
    _write_release_sources(source_path, architecture, "ultimate")
    rebuild_tag = f"2.4.0p1_{datetime.now(UTC):%Y%m%d}.17"
    image = docker_client.images.add(f"checkmk/check-mk-ultimate:{rebuild_tag}")

    _run_main(
        script,
        [
            "--branch=2.4.0",
            "--edition=ultimate",
            "--version=2.4.0p1",
            f"--source_path={source_path}",
            "--build_number=17",
            "--action=rebuild",
        ],
        monkeypatch,
    )

    assert "--no-cache" in docker_cli.read_text().splitlines()
    assert len(docker_client.images.images) == 1
    assert set(image.tags) == {
        f"checkmk/check-mk-ultimate:{rebuild_tag}",
        f"int-registry.lan.checkmk.net/ci-build-images/check-mk-ultimate:{rebuild_tag}",
    }
    assert (source_path / f"check-mk-ultimate-docker-{rebuild_tag}.tar.gz").exists()


def test_rebuild_sets_no_moving_tags_locally(
    script: ModuleType, docker_client: _FakeDockerClient, docker_cli: Path, tmp_path: Path
) -> None:
    """A release push on the same daemon pushes the local moving tags, so a rebuild must not
    move them before its own push"""
    if shutil.which("dpkg") is None:
        pytest.skip("build_image determines the architecture via dpkg")
    del docker_cli
    architecture = script.run_cmd(["dpkg", "--print-architecture"]).stdout.strip()
    source_path = tmp_path / "download"
    _write_release_sources(source_path, architecture)
    image = docker_client.images.add("checkmk/check-mk-pro:2.4.0p1_20261215.17")

    script.build_image(
        _args(
            source_path=str(source_path),
            image_cmk_base=None,
            no_cache=True,
            set_branch_latest_tag=True,
            set_latest_tag=True,
        ),
        "",
        "checkmk",
        "2.4.0p1_20261215.17",
        rebuild=True,
    )

    assert set(image.tags) == {"checkmk/check-mk-pro:2.4.0p1_20261215.17"}
