#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="comparison-overlap"
# mypy: disable-error-code="type-arg"

"""Build the CMK container

Usage:

Build .tar.gz file
may require the following env variables
- DOCKER_USERNAME=carl.lama
- DOCKER_PASSPHRASE=eatingHands

scripts/run-uvenv python \
buildscripts/scripts/build-cmk-container.py \
--branch=master \
--edition=pro \
--version=2023.10.17 \
--source_path=$PWD/download/2023.10.17 \
--action=build \
-vvvv

(Down)load .tar.gz file
may require the following env variables
- RELEASE_KEY=/path/to/id_rsa
- INTERNAL_DEPLOY_PORT=42
- INTERNAL_DEPLOY_DEST=user@some-domain.tld:/path/

scripts/run-uvenv python \
buildscripts/scripts/build-cmk-container.py \
--branch=2.2.0 \
--edition=pro \
--version=2.2.0p16 \
--version_rc_aware=2.2.0p16-rc3 \
--source_path=$PWD/download/2.2.0p16-rc3 \
--action=load \
-vvvv

Rebuild a released image with current OS packages, from the source tar.gz and deb file of
the release in --source_path, tagged <version>_<YYYYMMDD>.<build number>

scripts/run-uvenv python \
buildscripts/scripts/build-cmk-container.py \
--branch=2.5.0 \
--edition=pro \
--version=2.5.0p23 \
--source_path=$PWD/download/2.5.0p23 \
--build_number=17 \
--action=rebuild \
-vvvv
"""

import argparse
import gzip
import logging
import os
import re
import subprocess
import sys
from datetime import datetime, UTC
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from typing import NamedTuple

import docker
from docker.models.images import Image

from cmk.ccc.archive import CheckmkTarArchive

sys.path.insert(0, Path(__file__).parent.parent.parent.as_posix())
from buildscripts.scripts.docker_rebuild import rebuild_file_names, suffixed_tag
from buildscripts.scripts.lib.common import cwd, strtobool


class RegistryConfig(NamedTuple):
    url: str
    namespace: str
    username_env_var: str
    password_env_var: str


class ImageDistro(NamedTuple):
    codename: str
    mk_file: str
    base_image_alias: str


IMAGE_DISTROS = {
    "ubuntu-22.04": ImageDistro(
        codename="jammy",
        mk_file="omd/distros/UBUNTU_22.04.mk",
        base_image_alias="IMAGE_CMK_BASE",
    ),
    # Only used for the cloud edition (see build-cmk-image.groovy)
    "ubuntu-26.04": ImageDistro(
        codename="resolute",
        mk_file="omd/distros/UBUNTU_26.04.mk",
        base_image_alias="IMAGE_UBUNTU_26_04",
    ),
}


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Verbose mode (for even more output use -vvvv)",
    )

    parser.add_argument(
        "--branch",
        required=True,
        help="Branch to build with, e.g. '2.1.0', 'master', 'sandbox-user.name-lower-chars-only'",
    )
    parser.add_argument(
        "--edition",
        required=True,
        choices=["community", "pro", "ultimatemt", "ultimate", "cloud"],
        help="Checkmk edition to build",
    )
    parser.add_argument("--version", required=True, help="Version to build e.g. '2023.10.19'")
    parser.add_argument(
        "--source_path", required=True, help="Full path to downloaded tar.gz and deb files"
    )
    parser.add_argument(
        "--action",
        required=True,
        choices=["build", "rebuild", "load", "push", "check_local"],
        help="Action to perform",
    )
    parser.add_argument(
        "--version_rc_aware",
        help="RC aware version to load or check e.g. '2.2.0p16-rc3', required for these actions",
    )

    parser.add_argument(
        "--set_latest_tag",
        type=strtobool,
        nargs="?",
        const=True,
        default=False,
        help="Flag to set/push 'latest' tag to build image",
    )
    parser.add_argument(
        "--set_branch_latest_tag",
        type=strtobool,
        nargs="?",
        const=True,
        default=False,
        help="Flag to set/push 'BRANCHNAME-latest' tag to build image",
    )
    parser.add_argument(
        "--no_cache",
        type=strtobool,
        nargs="?",
        const=True,
        default=False,
        help="Flag to build image without docker cache",
    )
    parser.add_argument(
        "--image_cmk_base",
        help="Custom CMK base image, defaults to the checked in image alias of --distro",
    )
    parser.add_argument(
        "--distro",
        choices=IMAGE_DISTROS,
        default="ubuntu-22.04",
        help="Distro whose Checkmk package and base image the image is built from",
    )
    parser.add_argument(
        "--build_number",
        type=int,
        help="Number of the CI build, part of the tag <version>_<YYYYMMDD>.<build number> of a "
        "rebuild (a release build is number 0), required for --action=rebuild",
    )
    parser.add_argument(
        "--push_tag",
        help="Push this tag of a rebuild instead of the version, never the version itself",
    )

    # Checked after parsing, so --help lists all options
    args = parser.parse_args()
    if args.action in ["load", "check_local"] and not args.version_rc_aware:
        parser.error(f"--version_rc_aware is required for --action={args.action}")
    if args.action == "rebuild" and (args.build_number is None or args.build_number < 1):
        parser.error("--build_number of at least 1 is required for --action=rebuild")
    return args


LABEL_CREATED = "org.opencontainers.image.created"
LABEL_BUILD_NUMBER = "com.checkmk.image.build-number"


def run_cmd(
    cmd: list[str] | str,
    raise_exception: bool = True,
    print_stdout: bool = True,
) -> subprocess.CompletedProcess:
    completed_process = subprocess.run(cmd, encoding="utf-8", capture_output=True, check=False)
    if raise_exception and completed_process.returncode != 0:
        raise Exception(
            f"Failed to execute command '{' '.join(cmd)}' with: {completed_process.stdout}, {completed_process.stderr}"
        )

    if print_stdout:
        LOG.debug(completed_process.stdout.strip())

    return completed_process


logging.basicConfig(
    format="[%(asctime)s] [%(levelname)-8s] [%(funcName)-15s:%(lineno)4s] %(message)s",
    level=logging.WARNING,
)
LOG = logging.getLogger(__name__)

base_path = Path.cwd() / "tmp"
base_path.mkdir(parents=True, exist_ok=True)
tmp_path = mkdtemp(dir=base_path, suffix=".cmk-docker")
assert Path(tmp_path).exists()

docker_client = docker.from_env(timeout=1200)


def cleanup() -> None:
    """Cleanup"""
    LOG.info("Remove temporary directory '%s'", tmp_path)
    rmtree(tmp_path)


def docker_tag(
    args: argparse.Namespace,
    version_tag: str,
    registry: str,
    folder: str,
    target_version: str | None = None,
    *,
    daily_tag: bool = True,
    moving_tags: bool = True,
) -> None:
    """Tag docker image"""
    source_tag = f"checkmk/check-mk-{args.edition}:{version_tag}"
    this_repository = f"{registry}{folder}/check-mk-{args.edition}"

    if target_version is None:
        target_version = version_tag

    LOG.info("Creating tag ...")
    LOG.debug("target_version: %s", target_version)
    LOG.debug("args: %s", args)
    LOG.debug("version_tag: %s", version_tag)
    LOG.debug("registry: %s", registry)
    LOG.debug("folder: %s", folder)
    LOG.debug("target_version: %s", target_version)

    LOG.debug("Getting tagged image: %s", source_tag)
    image = docker_client.images.get(source_tag)
    LOG.debug("this image: %s", image)

    LOG.debug("placing new tag, repo: %s, tag: %s", this_repository, target_version)
    image.tag(
        repository=this_repository,
        tag=target_version,
    )
    LOG.debug("Done")

    if moving_tags and args.set_branch_latest_tag:
        LOG.info("Create '%s-latest' tag ...", args.branch)
        LOG.debug("placing new tag, repo: %s, tag: %s-latest", this_repository, args.branch)
        image.tag(
            repository=this_repository,
            tag=f"{args.branch}-latest",
        )
        LOG.debug("Done")
    elif daily_tag:
        LOG.info("Create 'daily' tag ...")
        LOG.debug("placing new tag, repo: %s, tag: %s-daily", this_repository, args.branch)
        image.tag(
            repository=this_repository,
            tag=f"{args.branch}-daily",
        )
        LOG.debug("Done")

    if moving_tags and args.set_latest_tag:
        LOG.info("Create 'latest' tag ...")

        LOG.debug("placing new tag, repo: %s, tag: latest", this_repository)
        image.tag(
            repository=this_repository,
            tag="latest",
        )
        LOG.debug("Done")

    image.reload()
    LOG.debug("Final image tags: %s", image.tags)


def docker_login(registry: str, docker_username: str, docker_passphrase: str) -> None:
    """Log into a registry"""
    LOG.info("Perform docker login to registry '%s' as user '%s' ...", registry, docker_username)
    docker_client.login(registry=registry, username=docker_username, password=docker_passphrase)


# A release: 2.5.0p23, 2.5.0b1. Dailies (2.5.0-2026.12.15) are no releases.
_RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+([pbi]\d+)?")


def _build_tag(image: Image, version_tag: str) -> str | None:
    """The tag <version>_<YYYYMMDD>.0 of a release image. Release builds are number 0, rebuilds
    count from 1 with the build number of the rebuild job: the tags of the two never collide and
    sort in build order. The build-number label keeps the number of the CI build."""
    labels = image.labels or {}
    if not labels.get(LABEL_BUILD_NUMBER) or not (created := labels.get(LABEL_CREATED)):
        return None
    build_date = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").date()
    return suffixed_tag(version_tag, build_date, 0)


def _push_tag(repository: str, tag: str) -> None:
    LOG.info("Pushing '%s' as '%s' ...", repository, tag)
    for line in docker_client.images.push(repository=repository, tag=tag, stream=True, decode=True):
        LOG.debug(line)
        if "error" in line:
            raise ValueError(f"Some error occurred during upload: {line}")


def docker_push_rebuild(
    args: argparse.Namespace,
    push_tag: str,
    registry_config: RegistryConfig,
) -> None:
    """Push a rebuild: its own tag and the moving tags that are requested, never the
    version tag of the release and never the daily tag"""
    this_repository = f"{registry_config.url}{registry_config.namespace}/check-mk-{args.edition}"
    docker_login(
        registry=registry_config.url,
        docker_username=os.environ[registry_config.username_env_var],
        docker_passphrase=os.environ[registry_config.password_env_var],
    )
    image = docker_client.images.get(f"{this_repository}:{push_tag}")
    moving_tags = [
        *([f"{args.branch}-latest"] if args.set_branch_latest_tag else []),
        *(["latest"] if args.set_latest_tag else []),
    ]
    # The image of the moving tag may have been pulled meanwhile, e.g. for a comparison.
    for tag in moving_tags:
        image.tag(repository=this_repository, tag=tag)
    for tag in [push_tag, *moving_tags]:
        _push_tag(this_repository, tag)


def docker_push(
    args: argparse.Namespace,
    version_tag: str,
    registry_config: RegistryConfig,
) -> None:
    """Push images to a registry"""
    if args.push_tag:
        docker_push_rebuild(args, args.push_tag, registry_config)
        return
    this_repository = f"{registry_config.url}{registry_config.namespace}/check-mk-{args.edition}"

    docker_login(
        registry=registry_config.url,
        docker_username=os.environ[registry_config.username_env_var],
        docker_passphrase=os.environ[registry_config.password_env_var],
    )

    if "-rc" in version_tag:
        LOG.info("%s was a release candidate, do a retagging before pushing", version_tag)
        version_tag = re.sub("-rc[0-9]*", "", version_tag)
        docker_tag(
            args=args,
            version_tag=version_tag,
            registry=registry_config.url,
            folder=registry_config.namespace,
            target_version=version_tag,
        )

    LOG.info("Pushing '%s' as '%s' ...", this_repository, version_tag)
    resp = docker_client.images.push(
        repository=this_repository, tag=version_tag, stream=True, decode=True
    )
    for line in resp:
        LOG.debug(line)
        if "error" in line:
            raise ValueError(f"Some error occurred during upload: {line}")

    image = docker_client.images.get(f"{this_repository}:{version_tag}")
    if _RELEASE_VERSION.fullmatch(version_tag) and (build_tag := _build_tag(image, version_tag)):
        image.tag(repository=this_repository, tag=build_tag)
        _push_tag(this_repository, build_tag)

    if args.set_branch_latest_tag:
        LOG.info("Pushing '%s' as '%s-latest' ...", this_repository, args.branch)
        resp = docker_client.images.push(
            repository=this_repository, tag=f"{args.branch}-latest", stream=True, decode=True
        )
    else:
        LOG.info("Pushing '%s' as '%s-daily' ...", this_repository, args.branch)
        resp = docker_client.images.push(
            repository=this_repository, tag=f"{args.branch}-daily", stream=True, decode=True
        )

    for line in resp:
        LOG.debug(line)
        if "error" in line:
            raise ValueError(f"Some error occurred during upload: {line}")

    if args.set_latest_tag:
        LOG.info("Pushing '%s' as 'latest' ...", this_repository)
        resp = docker_client.images.push(
            repository=this_repository, tag="latest", stream=True, decode=True
        )
        for line in resp:
            LOG.debug(line)
            if "error" in line:
                raise ValueError(f"Some error occurred during upload: {line}")


def needed_packages(mk_file: str, output_file: str) -> None:
    """Extract needed packages from MK file"""
    packages = []
    with open(Path(mk_file).resolve()) as file:
        lines = [line.rstrip() for line in file]
        for line in lines:
            this = re.findall(r"^(OS_PACKAGES\s*\+=\s*)(.*?)(?=#|$)", line)
            if len(this):
                packages.append(this[0][-1].strip())

    LOG.debug("Needed packages based on %s: %s", mk_file, packages)
    LOG.debug("Save needed-packages file to '%s'", output_file)
    with open(output_file, "w") as file:
        file.write(" ".join(packages))


def docker_load(args: argparse.Namespace, version_tag: str, registry: str, folder: str) -> None:
    """Load image from tar.gz file"""
    tar_name = f"check-mk-{args.edition}-docker-{args.version}.tar.gz"
    this_repository = f"{registry}{folder}/check-mk-{args.edition}"

    with cwd(tmp_path):
        LOG.debug("Now at: %s", os.getcwd())
        LOG.debug("Loading image '%s' ...", tar_name)

        with gzip.open(tar_name, "rb") as tar_ball:
            # We are reading the content in one go before loading it,
            # because directly passing the filehandle to the load function
            # stopped working.
            file_content = tar_ball.read()

        loaded_image = docker_client.images.load(file_content)[0]

    LOG.debug("Create '%s:%s' tag ...", this_repository, version_tag)
    loaded_image.tag(
        repository=this_repository,
        tag=version_tag,
    )


def check_for_local_image(
    args: argparse.Namespace, version_tag: str, registry: str, folder: str
) -> bool:
    """Check whether image is locally available"""
    image_name_with_tag = f"{registry}{folder}/check-mk-{args.edition}:{version_tag}"

    try:
        docker_client.images.get(image_name_with_tag)
        LOG.info("%s locally available", image_name_with_tag)
        return True
    except docker.errors.ImageNotFound:
        LOG.info("%s not found locally, please pull or load it", image_name_with_tag)
        return False


def log_installed_packages(image_ref: str) -> list[str]:
    """Log the OS packages of an image with their versions, one per line"""
    output: str = run_cmd(
        cmd=[
            "docker",
            "run",
            "--rm",
            "--entrypoint=dpkg-query",
            image_ref,
            "--show",
            "--showformat=${Package} ${Version}\n",
        ],
        print_stdout=False,
    ).stdout
    packages = output.splitlines()
    LOG.info("Installed packages of %s:", image_ref)
    for package in packages:
        LOG.info(package)
    return packages


def build_tar_gz(
    args: argparse.Namespace,
    version_tag: str,
    docker_path: str,
    docker_repo_name: str,
    build_date: str,
    *,
    tar_name: str | None = None,
    aliases_dir: Path = Path(__file__).parent.parent / "docker_image_aliases",
) -> None:
    """Build the check-mk-EDITION-docker-VERSION.tar.gz file"""
    if args.image_cmk_base in (None, "", "None", "null"):
        # make it more ugly and less professional if possible, still to good to maintain
        image_cmk_base = run_cmd(
            cmd=[
                sys.executable,
                str(aliases_dir / "resolve.py"),
                IMAGE_DISTROS[args.distro].base_image_alias,
            ]
        ).stdout.strip()
    else:
        image_cmk_base = args.image_cmk_base

    buildargs = {
        "CMK_VERSION": args.version,
        "CMK_EDITION": args.edition,
        "IMAGE_CMK_BASE": image_cmk_base,
        "DISTRO_CODENAME": IMAGE_DISTROS[args.distro].codename,
        "BUILD_DATE": build_date,
        **({"BUILD_NUMBER": str(args.build_number)} if args.build_number is not None else {}),
    }
    this_tag = f"{docker_repo_name}/check-mk-{args.edition}:{version_tag}"
    if tar_name is None:
        tar_name = f"check-mk-{args.edition}-docker-{args.version}.tar.gz"

    with cwd(docker_path):
        LOG.debug("Now at: %s", os.getcwd())
        LOG.debug(
            "Building image '%s', tagged: '%s', buildargs: '%s', nocache: '%s' ...",
            docker_path,
            this_tag,
            buildargs,
            args.no_cache,
        )
        # The Dockerfile needs BuildKit (RUN --mount), which docker-py does not support
        completed_process = run_cmd(
            cmd=[
                "docker",
                "buildx",
                "build",
                # Make the image available to docker_client
                "--load",
                # Keep a single image manifest, without an attestation manifest
                "--provenance=false",
                "--progress=plain",
                *(["--no-cache"] if args.no_cache else []),
                *(f"--build-arg={key}={value}" for key, value in buildargs.items()),
                f"--tag={this_tag}",
                docker_path,
            ]
        )
        for line in completed_process.stderr.splitlines():
            LOG.debug(line)
        image = docker_client.images.get(this_tag)
        LOG.debug("Built image: %s", image)
        log_installed_packages(this_tag)

        LOG.info("Creating Image-Tarball %s ...", tar_name)
        if "-rc" in version_tag:
            LOG.info(
                "%s contains rc information, do a retagging before docker save with %s.",
                version_tag,
                args.version,
            )

            # image.tag() is required to make image.save() work properly.
            # See docs of image.save(chunk_size=2097152, named=False):
            # If set to True, the first tag in the tags list will be used to identify the image.
            # Alternatively, any element of the tags list can be used as an argument to use that specific tag as the saved identifier.
            image.tag(
                repository=f"{docker_repo_name}/check-mk-{args.edition}",
                tag=f"{args.version}",
            )
            # reload this object from the server and update attrs
            image.reload()
            LOG.debug("Image tags after re-tagging: %s", image.tags)
            this_tag = f"{docker_repo_name}/check-mk-{args.edition}:{args.version}"
            with gzip.open(tar_name, "wb") as tar_ball:
                # image.save() can only take elements of the tags list of an image
                # as new tags are appended to the list of tags, the "oldest" one would be used if nothing is specified by the named keyword
                for chunk in image.save(named=this_tag):
                    tar_ball.write(chunk)
            LOG.debug(
                (
                    "Remove image %s now, it will be loaded from tar.gz at a later point again, "
                    "see CMK-16498"
                ),
                this_tag,
            )
            docker_client.images.remove(image=this_tag)
        else:
            with gzip.open(tar_name, "wb") as tar_ball:
                for chunk in image.save(named=this_tag):
                    tar_ball.write(chunk)


def build_image(
    args: argparse.Namespace,
    registry: str,
    folder: str,
    version_tag: str,
    docker_repo_name: str = "checkmk",
    *,
    rebuild: bool = False,
) -> None:
    """Build an image, create a tar ball and tag the image

    A rebuild takes all build inputs from the source tar.gz of the release, not from this
    checkout, and names the tar ball after its tag."""
    source_dir = Path(f"{tmp_path}/check-mk-{args.edition}-{args.version}")
    docker_path = f"{source_dir}/docker_image"
    docker_image_archive = (
        rebuild_file_names(args.edition, version_tag)[0]
        if rebuild
        else f"check-mk-{args.edition}-docker-{args.version}.tar.gz"
    )
    pkg_name = f"check-mk-{args.edition}-{args.version}"
    architecture = run_cmd(cmd=["dpkg", "--print-architecture"]).stdout.strip()
    distro = IMAGE_DISTROS[args.distro]
    pkg_file = f"{pkg_name}_0.{distro.codename}_{architecture}.deb"

    LOG.debug("docker_path: %s", docker_path)
    LOG.debug("docker_image_archive: %s", docker_image_archive)
    LOG.debug("pkg_name: %s", pkg_name)
    LOG.debug("architecture: %s", architecture)
    LOG.debug("pkg_file: %s", pkg_file)

    LOG.info("Unpack source tar to %s", tmp_path)
    with CheckmkTarArchive.from_path(
        Path(f"{args.source_path}/check-mk-{args.edition}-{args.version}.tar.gz")
    ) as archive:
        archive.extractall(tmp_path)

    LOG.info("Copy debian package ...")
    run_cmd(cmd=["cp", f"{args.source_path}/{pkg_file}", docker_path])

    LOG.info("Building container image ...")
    if version_tag is None:
        raise Exception("Required VERSION_TAG is not set.")
    needed_packages(
        mk_file=str(source_dir / distro.mk_file) if rebuild else distro.mk_file,
        output_file=f"{docker_path}/needed-packages",
    )

    build_tar_gz(
        args=args,
        version_tag=version_tag,
        docker_path=docker_path,
        docker_repo_name=docker_repo_name,
        build_date=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        tar_name=docker_image_archive,
        **({"aliases_dir": source_dir / "buildscripts/docker_image_aliases"} if rebuild else {}),
    )

    LOG.info("Move Image-Tarball ...")
    run_cmd(cmd=["mv", "-v", f"{docker_path}/{docker_image_archive}", args.source_path])

    docker_tag(
        args=args,
        version_tag=version_tag,
        registry=registry,
        folder=folder,
        # A rebuild sets the moving tags right before pushing them, see docker_push_rebuild
        daily_tag=not rebuild,
        moving_tags=not rebuild,
    )


def main() -> None:
    args: argparse.Namespace = parse_arguments()

    dockerhub = RegistryConfig(
        url="",  # That's basically dockerhub
        namespace="checkmk",
        username_env_var="DOCKER_USERNAME",
        password_env_var="DOCKER_PASSPHRASE",
    )
    nexus = RegistryConfig(
        url="artifacts.lan.tribe29.com:4000",
        namespace="",
        username_env_var="NEXUS_USERNAME",
        password_env_var="NEXUS_PASSWORD",
    )

    LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"][::-1]
    LOG.setLevel(LOG_LEVELS[min(len(LOG_LEVELS) - 1, max(args.verbose, 0))])

    LOG.debug("Docker version: %r", docker_client.info()["ServerVersion"])
    LOG.debug("args: %s", args)

    match args.edition:
        case "community" | "pro" | "ultimatemt":
            registries = [dockerhub]
        case "ultimate":
            registries = [dockerhub, nexus]
        case "cloud":
            registries = [nexus]
        case _:
            raise Exception(f"ERROR: Unknown edition '{args.edition}'")

    # remove potential meta data of tag
    version_tag = Path(args.source_path).name.split("+")[0]

    LOG.debug("tmp_path: %s", tmp_path)
    LOG.debug("version_tag: %s", version_tag)
    LOG.debug("registry: %s", registries)
    LOG.debug("base_path: %s", base_path)

    if args.action == "rebuild":
        # A rebuild is about current OS packages, so no layer may come from the cache. It is
        # built once and tagged for every registry.
        args.no_cache = True
        rebuild_tag = suffixed_tag(args.version, datetime.now(UTC).date(), args.build_number)
        LOG.info("Rebuilding as %s", rebuild_tag)
        build_image(
            args=args,
            registry=registries[0].url,
            folder=registries[0].namespace,
            version_tag=rebuild_tag,
            rebuild=True,
        )
        for registry in registries[1:]:
            docker_tag(
                args=args,
                version_tag=rebuild_tag,
                registry=registry.url,
                folder=registry.namespace,
                daily_tag=False,
                moving_tags=False,
            )
        return

    for registry in registries:
        match args.action:
            case "build":
                build_image(
                    args=args,
                    registry=registry.url,
                    folder=registry.namespace,
                    version_tag=version_tag,
                )
            case "push":
                docker_push(
                    args=args,
                    registry_config=registry,
                    version_tag=version_tag,
                )
            case "load":
                if check_for_local_image(
                    args=args,
                    registry=registry.url,
                    folder=registry.namespace,
                    version_tag=args.version,
                ):
                    return
                LOG.info("Image not found locally, trying to download it ...")
                if release_key := os.environ.get("RELEASE_KEY"):
                    internal_deploy_port = os.environ.get("INTERNAL_DEPLOY_PORT")
                    internal_deploy_dest = os.environ.get("INTERNAL_DEPLOY_DEST")
                    file_pattern = f"check-mk-{args.edition}-docker-{args.version}.tar.gz"
                    run_cmd(
                        cmd=[
                            "rsync",
                            "--recursive",
                            "--links",
                            "--perms",
                            "--times",
                            "--verbose",
                            "-e",
                            f"ssh -o StrictHostKeyChecking=no -i {release_key} -p {internal_deploy_port}",
                            f"{internal_deploy_dest}/{args.version_rc_aware}/{file_pattern}",
                            f"{tmp_path}/",
                        ]
                    )
                else:
                    raise SystemExit(
                        "RELEASE_KEY not found in env, required to download image via rsync"
                    )
                docker_load(
                    args=args,
                    registry=registry.url,
                    folder=registry.namespace,
                    version_tag=args.version,
                )
            case "check_local":
                if not check_for_local_image(
                    args=args,
                    registry=registry.url,
                    folder=registry.namespace,
                    version_tag=args.version,
                ):
                    raise SystemExit("Image not found locally")
            case _:
                raise Exception(
                    f"Unknown action: {args.action}, should be prevented by argparse options"
                )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Feigling")
    except Exception as e:
        raise e
    finally:
        cleanup()
