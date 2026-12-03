#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Install and operate a single Checkmk site using Helm, kubectl and native OMD tools."""

import argparse
import contextlib
import copy
import gzip
import hashlib
import json
import logging
import re
import secrets
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO, TypedDict

logger = logging.getLogger(__name__)


class SecretReference(TypedDict):
    name: str
    key: str


class ValueSource(TypedDict):
    secretKeyRef: SecretReference


class EnvironmentVariable(TypedDict, total=False):
    name: str
    value: str
    valueFrom: ValueSource


class Container(TypedDict):
    image: str
    env: list[EnvironmentVariable]


class PodSpec(TypedDict):
    containers: list[Container]
    volumes: list[dict[str, object]]


class PodTemplate(TypedDict):
    spec: PodSpec


class ResourceSpec(TypedDict, total=False):
    template: PodTemplate
    replicas: int


class Resource(TypedDict):
    spec: ResourceSpec


class TLSReference(TypedDict):
    secretName: str


class IngressSpecification(TypedDict):
    ingressClassName: str
    tls: list[TLSReference]


class IngressResource(TypedDict):
    spec: IngressSpecification


class PodMetadata(TypedDict):
    labels: dict[str, str]


class OperationPod(TypedDict):
    metadata: PodMetadata
    spec: PodSpec


class BackupMetadata(TypedDict):
    site: str
    image: str
    sha256: str


class Commands:
    def run(self, arguments: Sequence[str], *, data: str | None = None, check: bool = True) -> str:
        return subprocess.run(
            list(arguments), input=data, capture_output=True, text=True, check=check
        ).stdout

    def stream(self, arguments: Sequence[str], output: IO[bytes]) -> None:
        subprocess.run(list(arguments), stdout=output, check=True)


class Installation:
    def __init__(self, namespace: str, release: str, commands: Commands | None = None) -> None:
        for value in (namespace, release):
            if len(value) > 40 or not re.fullmatch(r"[a-z]([-a-z0-9]*[a-z0-9])?", value):
                raise ValueError(
                    "Namespace and release must be DNS labels of at most 40 characters"
                )
        self.namespace = namespace
        self.release = release
        self.name = release + "-server"
        self.commands = commands or Commands()
        self.execution_target = "statefulset/" + self.name

    def kubectl(self, *arguments: str, data: str | None = None, check: bool = True) -> str:
        return self.commands.run(
            ["kubectl", "-n", self.namespace, *arguments], data=data, check=check
        )

    def resource(self) -> Resource | None:
        result = self.kubectl("get", "statefulset", self.name, "--ignore-not-found", "-o", "json")
        return json.loads(result) if result.strip() else None

    def execute(self, *arguments: str) -> str:
        return self.kubectl("exec", self.execution_target, "--", *arguments)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        name = self.release + "-operation"
        self.kubectl("create", "configmap", name, "--from-literal=operation=checkmk-cli")
        try:
            yield
        finally:
            self.kubectl("delete", "configmap", name)

    def backup(self, destination: Path) -> BackupMetadata:
        resource = self.resource()
        if resource is None:
            raise ValueError("No installed Checkmk site to back up")
        container = resource["spec"]["template"]["spec"]["containers"][0]
        site = next(item["value"] for item in container["env"] if item["name"] == "CMK_SITE_ID")
        destination.mkdir(mode=0o700, parents=True, exist_ok=False)
        partial = destination / "site.tar.gz.partial"
        # OMD provides a consistent live backup, including its RRD journal.
        with partial.open("xb") as output:
            partial.chmod(0o600)
            self.commands.stream(
                [
                    "kubectl",
                    "-n",
                    self.namespace,
                    "exec",
                    self.execution_target,
                    "--",
                    "flock",
                    f"/omd/sites/{site}/var/kubernetes-inventory.lock",
                    "omd",
                    "backup",
                    site,
                    "-",
                ],
                output,
            )
        validate_archive(partial)
        archive = destination / "site.tar.gz"
        partial.rename(archive)
        metadata: BackupMetadata = {
            "site": site,
            "image": container["image"],
            "sha256": checksum(archive),
        }
        (destination / "metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
        values = self.commands.run(
            ["helm", "get", "values", self.release, "-n", self.namespace, "--all", "-o", "json"]
        )
        (destination / "values.json").write_text(values)
        return metadata

    def restore(self, source: Path, safety_backup: Path) -> None:
        metadata = validate_backup(source)
        resource = self.resource()
        if resource is None:
            raise ValueError(
                "Install a fresh target release with the backup image before restoring"
            )
        container = resource["spec"]["template"]["spec"]["containers"][0]
        site = next(item["value"] for item in container["env"] if item["name"] == "CMK_SITE_ID")
        if container["image"] != metadata["image"] or site != metadata["site"]:
            raise ValueError("Restore requires the backup's exact image and site name")
        operation_name = self.release + "-restore"
        existing = self.kubectl("get", "pod", operation_name, "--ignore-not-found", "-o", "json")
        if existing.strip():
            operation: OperationPod = json.loads(existing)
            if (
                operation["metadata"]["labels"].get("checkmk-operation") != "restore"
                or operation["spec"]["containers"][0]["image"] != metadata["image"]
                or resource["spec"].get("replicas", 1) != 0
            ):
                raise ValueError("Conflicting recovery pod; inspect it before continuing")
            self.execution_target = "pod/" + operation_name
        self.backup(safety_backup)
        self.execute("touch", "/omd/sites/.checkmk-maintenance")
        if not existing.strip():
            self.kubectl("scale", "statefulset/" + self.name, "--replicas=0")
            self.kubectl("wait", "--for=delete", "pod/" + self.name + "-0", "--timeout=300s")
            specification: dict[str, object] = copy.deepcopy(
                dict(resource["spec"]["template"]["spec"])
            )
            worker: dict[str, object] = copy.deepcopy(dict(container))
            for key in ("startupProbe", "readinessProbe", "livenessProbe", "lifecycle"):
                worker.pop(key, None)
            mounts = worker["volumeMounts"]
            if not isinstance(mounts, list):
                raise ValueError("Expected container volume mounts")
            worker["volumeMounts"] = [mount for mount in mounts if mount["name"] != "site-tmp"]
            worker["command"] = ["/docker-entrypoint.sh"]
            worker["args"] = ["sleep", "infinity"]
            specification["containers"] = [worker]
            specification["volumes"] = [
                volume
                for volume in resource["spec"]["template"]["spec"]["volumes"]
                if volume["name"] != "site-tmp"
            ]
            specification["restartPolicy"] = "Never"
            specification["automountServiceAccountToken"] = False
            specification["terminationGracePeriodSeconds"] = 30
            manifest = {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {
                    "name": operation_name,
                    "labels": {
                        "checkmk-operation": "restore",
                        "app.kubernetes.io/instance": self.release,
                    },
                },
                "spec": specification,
            }
            self.kubectl("create", "-f", "-", data=json.dumps(manifest))
            self.execution_target = "pod/" + operation_name
        self.kubectl("wait", "--for=condition=Ready", "pod/" + operation_name, "--timeout=300s")
        remote_directory = self.execute("mktemp", "-d").strip()
        remote = remote_directory + "/site.tar.gz"
        try:
            self.kubectl("cp", str(source / "site.tar.gz"), operation_name + ":" + remote)
            native_commands = [
                # Recreate the Debian system Apache membership lost on pod replacement.
                ["usermod", "-a", "-G", site, "www-data"],
                [
                    "chown",
                    f"{site}:{site}",
                    remote_directory,
                    remote,
                    str(Path("/omd/sites") / site / "tmp"),
                ],
                ["su", "-", site, "-c", shlex.join(["omd", "restore", "--reuse", remote])],
                ["bash", "/opt/checkmk-kubernetes/tuning.sh"],
            ]
            script = "set -e\numask 077\nexec > /omd/sites/.checkmk-restore.log 2>&1\n" + "\n".join(
                shlex.join(command) for command in native_commands
            )
            try:
                self.execute(
                    "flock",
                    "--close",
                    f"/omd/sites/{site}/var/kubernetes-inventory.lock",
                    "bash",
                    "-ec",
                    script,
                )
            except subprocess.CalledProcessError as error:
                diagnostic = self.execute("tail", "-n", "40", "/omd/sites/.checkmk-restore.log")
                raise ValueError(
                    "Native restore failed; recovery pod remains available:\n" + diagnostic
                ) from error
        finally:
            self.execute("rm", "-f", remote)
            self.execute("rmdir", remote_directory)
        self.execute("rm", "/omd/sites/.checkmk-maintenance")
        self.kubectl("delete", "pod", operation_name, "--wait=true")
        self.execution_target = "statefulset/" + self.name
        self.kubectl("scale", "statefulset/" + self.name, "--replicas=1")
        self.kubectl("rollout", "status", "statefulset/" + self.name, "--timeout=600s")
        self.execute("omd", "status", site)


def checksum(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def validate_archive(path: Path) -> None:
    # This standalone installer cannot import cmk.ccc; it only inspects headers, never extracts.
    found = False
    with gzip.open(path, "rb") as stream:
        # astrein: disable=tarfile-open-read
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                found |= member.name.endswith("/etc/omd/site.conf")
        # Consume the gzip trailer as well, so truncation/CRC failures cannot pass validation.
        while stream.read(1024 * 1024):
            pass
    if not found:
        raise ValueError("Archive does not contain an OMD site configuration")


def validate_backup(directory: Path) -> BackupMetadata:
    metadata: BackupMetadata = json.loads((directory / "metadata.json").read_text())
    if not metadata.get("site") or not metadata.get("image"):
        raise ValueError("Backup metadata must include site and image")
    archive = directory / "site.tar.gz"
    if checksum(archive) != metadata.get("sha256"):
        raise ValueError("Backup checksum does not match; refusing restore")
    validate_archive(archive)
    return metadata


def site_identity(resource: Resource) -> tuple[str, str]:
    specification = resource["spec"]["template"]["spec"]
    container = specification["containers"][0]
    site = next(item["value"] for item in container["env"] if item["name"] == "CMK_SITE_ID")
    claim = next(
        volume["persistentVolumeClaim"]
        for volume in specification["volumes"]
        if volume["name"] == "sites"
    )
    if not isinstance(claim, dict):
        raise ValueError("Expected a persistent site volume")
    return site, str(claim["claimName"])


def deploy(
    installation: Installation, arguments: argparse.Namespace, helm_options: list[str]
) -> None:
    with tempfile.TemporaryDirectory(prefix="checkmk-helm-") as directory:
        commands = installation.commands
        chart = Path(__file__).resolve().parent / "checkmk"
        secret = installation.release + "-admin"
        defaults = Path(directory) / "defaults.json"
        defaults.write_text(json.dumps({"admin": {"existingSecret": secret}}))
        options = ["-f", str(defaults)] + [
            item for path in arguments.values for item in ("-f", str(path))
        ]
        options += helm_options
        if arguments.production:
            options += ["--set", "deploymentMode=production"]
        if arguments.no_monitoring:
            options += ["--set", "monitoring.enabled=false"]
        if arguments.admin_secret:
            options += ["--set-string", "admin.existingSecret=" + arguments.admin_secret]
        rendered = commands.run(
            [
                "helm",
                "template",
                installation.release,
                str(chart),
                "-n",
                installation.namespace,
                *options,
                "--show-only",
                "templates/statefulset.yaml",
            ]
        )
        desired: Resource = json.loads(
            commands.run(
                [
                    "kubectl",
                    "create",
                    "--dry-run=client",
                    "--validate=false",
                    "-f",
                    "-",
                    "-o",
                    "json",
                ],
                data=rendered,
            )
        )
        environment = desired["spec"]["template"]["spec"]["containers"][0]["env"]
        mode = next(
            (item["value"] for item in environment if item["name"] == "CMK_DEPLOYMENT_MODE"),
            "development",
        )
        if mode == "production":
            ingress_yaml = commands.run(
                [
                    "helm",
                    "template",
                    installation.release,
                    str(chart),
                    "-n",
                    installation.namespace,
                    *options,
                    "--show-only",
                    "templates/ingress.yaml",
                ]
            )
            ingress: IngressResource = json.loads(
                commands.run(
                    [
                        "kubectl",
                        "create",
                        "--dry-run=client",
                        "--validate=false",
                        "-f",
                        "-",
                        "-o",
                        "json",
                    ],
                    data=ingress_yaml,
                )
            )
            commands.run(["kubectl", "get", "ingressclass", ingress["spec"]["ingressClassName"]])
            certificate = ingress["spec"]["tls"][0]["secretName"]
            if (
                installation.kubectl("get", "secret", certificate, "-o", "jsonpath={.type}")
                != "kubernetes.io/tls"
            ):
                raise ValueError("Production Ingress requires an existing kubernetes.io/tls Secret")
        namespace = commands.run(
            [
                "kubectl",
                "create",
                "namespace",
                installation.namespace,
                "--dry-run=client",
                "-o",
                "yaml",
            ]
        )
        commands.run(["kubectl", "apply", "-f", "-"], data=namespace)
        with installation.lock():
            current = installation.resource()
            if current is not None:
                if site_identity(current) != site_identity(desired):
                    raise ValueError(
                        "Changing an installed site name or PVC requires a separate migration"
                    )
                old_image = current["spec"]["template"]["spec"]["containers"][0]["image"]
                new_image = desired["spec"]["template"]["spec"]["containers"][0]["image"]
                if old_image != new_image:
                    if not arguments.upgrade or arguments.backup_dir is None:
                        raise ValueError("Image changes require --upgrade and --backup-dir")
                    installation.backup(arguments.backup_dir)
            reference = next(
                item["valueFrom"]["secretKeyRef"]
                for item in environment
                if item["name"] == "CMK_PASSWORD"
            )
            selected_secret = reference["name"]
            found = installation.kubectl(
                "get", "secret", selected_secret, "--ignore-not-found", "-o", "name"
            )
            if not found.strip():
                if current is not None:
                    raise ValueError(
                        "Admin Secret is missing for an existing site; restore its credentials "
                        "before deploying"
                    )
                if arguments.admin_secret or selected_secret != secret:
                    raise ValueError("The supplied admin Secret does not exist")
                manifest = {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "metadata": {"name": secret},
                    "stringData": {reference["key"]: secrets.token_hex(24)},
                }
                installation.kubectl("create", "-f", "-", data=json.dumps(manifest))
            commands.run(
                [
                    "helm",
                    "upgrade",
                    "--install",
                    installation.release,
                    str(chart),
                    "-n",
                    installation.namespace,
                    *options,
                    "--wait",
                    "--timeout",
                    "15m",
                ]
            )
            if (
                (current is None or arguments.sync)
                and not arguments.no_monitoring
                and not arguments.skip_bootstrap
            ):
                specification = desired["spec"]["template"]["spec"]["containers"][0]
                enabled = next(
                    item["value"]
                    for item in specification["env"]
                    if item["name"] == "CMK_MONITORING_ENABLED"
                )
                if enabled == "true":
                    installation.execute("python3", "/opt/checkmk-kubernetes/bootstrap.py")
        logger.warning(
            "Checkmk is ready in namespace %(namespace)s, release %(release)s",
            {
                "namespace": installation.namespace,
                "release": installation.release,
            },
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("deploy", "backup", "restore", "status", "sync"):
        command = subparsers.add_parser(name)
        command.add_argument("--namespace", default="checkmk")
        command.add_argument("--release", default="checkmk")
        if name == "deploy":
            command.add_argument("-f", "--values", type=Path, action="append", default=[])
            command.add_argument("--production", action="store_true")
            command.add_argument("--no-monitoring", action="store_true")
            command.add_argument("--sync", action="store_true")
            command.add_argument("--skip-bootstrap", action="store_true")
            command.add_argument("--upgrade", action="store_true")
            command.add_argument("--backup-dir", type=Path)
            command.add_argument("--admin-secret")
        if name == "backup":
            command.add_argument("--output", type=Path, required=True)
        if name == "restore":
            command.add_argument("--from", dest="source", type=Path, required=True)
            command.add_argument("--safety-backup", type=Path, required=True)
            command.add_argument("--replace", action="store_true", required=True)
    arguments, extra = parser.parse_known_args(argv)
    if extra and (arguments.command != "deploy" or extra[0] != "--"):
        parser.error("Extra Helm options must follow --")
    try:
        installation = Installation(arguments.namespace, arguments.release)
    except ValueError as error:
        parser.error(str(error))
    for tool in ("helm", "kubectl"):
        if shutil.which(tool) is None:
            parser.error(f"Missing required tool: {tool}")
    try:
        if arguments.command == "deploy":
            deploy(installation, arguments, extra[1:])
        elif arguments.command == "status":
            logger.warning(
                "%(status)s", {"status": installation.kubectl("get", "pods,pvc,service,ingress")}
            )
        else:
            with installation.lock():
                if arguments.command == "backup":
                    installation.backup(arguments.output)
                elif arguments.command == "restore":
                    installation.restore(arguments.source, arguments.safety_backup)
                elif arguments.command == "sync":
                    installation.execute("python3", "/opt/checkmk-kubernetes/bootstrap.py")
    except (
        ValueError,
        OSError,
        subprocess.CalledProcessError,
        tarfile.TarError,
        EOFError,
    ) as error:
        if isinstance(error, subprocess.CalledProcessError):
            problem = f"Command failed: {shlex.join(error.cmd)}\n{error.stderr or ''}"
        else:
            problem = str(error)
    else:
        return
    logger.error("%(problem)s", {"problem": problem})
    raise SystemExit(1)


if __name__ == "__main__":
    main()
