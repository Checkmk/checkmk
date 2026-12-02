#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field

import yaml

from cmk.ccc.version import __version__, Version

from .helm import monitoring_values, MonitoringSettings

CHART_REFERENCE = "oci://ghcr.io/checkmk/charts/checkmk-agent"


@dataclass(frozen=True, kw_only=True)
class DeploymentBundle:
    files: dict[str, str] = field(repr=False)
    commands: str
    chart_version_range: str


@dataclass(frozen=True, kw_only=True)
class NodePortExposure:
    port: int = 30050
    tls_secret_name: str = ""


@dataclass(frozen=True, kw_only=True)
class LoadBalancerExposure:
    source_ranges: tuple[str, ...] = ()
    tls_secret_name: str = ""


@dataclass(frozen=True, kw_only=True)
class ClusterIPExposure:
    """The user exposes the ClusterIP Service themselves, e.g. with Gateway API or a Route."""

    tls_secret_name: str = ""


@dataclass(frozen=True, kw_only=True)
class IngressExposure:
    """TLS terminates at the Ingress controller, so the Secret is used there, not in the pod."""

    host: str
    class_name: str = ""
    tls_secret_name: str = ""


type PullExposure = NodePortExposure | LoadBalancerExposure | ClusterIPExposure | IngressExposure


# The chart's default port of the pull Service, which a LoadBalancer exposes as is.
_PULL_SERVICE_PORT = 10050


def pull_base_url(exposure: PullExposure) -> str | None:
    """Return the base URL, with a placeholder if the address is only assigned on deployment."""
    match exposure:
        case LoadBalancerExposure(tls_secret_name=tls_secret_name):
            scheme = "https" if tls_secret_name else "http"
            return f"{scheme}://<load balancer address>:{_PULL_SERVICE_PORT}"
        case IngressExposure(host=host, tls_secret_name=tls_secret_name):
            return f"{'https' if tls_secret_name else 'http'}://{host}"
        case _:
            return None


def pull_deployment(
    monitoring: MonitoringSettings,
    *,
    release_name: str,
    namespace: str,
    shared_secret: str,
    exposure: PullExposure,
    checkmk_version: str = __version__,
) -> DeploymentBundle:
    """Generate an authenticated pull deployment and installation commands.

    The caller validates deployment settings and persists the shared secret in the password store.
    """
    if not shared_secret:
        raise ValueError("The pull shared secret must not be empty")
    secret_name = f"{release_name}-pull-secret"
    return _deployment_bundle(
        values=_pull_values(monitoring, secret_name, exposure),
        secret=_secret_manifest(secret_name, namespace, {"secret": shared_secret}),
        secret_filename="pull-secret.yaml",
        release_name=release_name,
        namespace=namespace,
        checkmk_version=checkmk_version,
    )


def push_deployment(
    monitoring: MonitoringSettings,
    *,
    release_name: str,
    namespace: str,
    receiver_url: str,
    registration_token: str,
    site_ca_certificate: str,
    checkmk_version: str = __version__,
) -> DeploymentBundle:
    """Generate push deployment files from validated settings and supplied registration credentials."""
    if not registration_token or not site_ca_certificate:
        raise ValueError("Push registration requires a token and site CA certificate")

    secret_name = f"{release_name}-push-registration"
    return _deployment_bundle(
        values={
            **monitoring_values(monitoring),
            "push": {
                "enabled": True,
                "url": receiver_url,
                "registrationSecret": secret_name,
            },
            "pull": {"enabled": False},
        },
        secret=_secret_manifest(
            secret_name,
            namespace,
            {"token": registration_token, "site-ca-pem": site_ca_certificate},
        ),
        secret_filename="push-registration-secret.yaml",
        release_name=release_name,
        namespace=namespace,
        checkmk_version=checkmk_version,
    )


def _deployment_bundle(
    *,
    values: Mapping[str, object],
    secret: Mapping[str, object],
    secret_filename: str,
    release_name: str,
    namespace: str,
    checkmk_version: str,
) -> DeploymentBundle:
    version_base = Version.from_str(checkmk_version).base
    if version_base is None:
        raise ValueError("The chart version requires a Checkmk release with a major/minor version")
    # Chart and Checkmk patch versions advance independently within the same major/minor line.
    chart_version_range = f"~{version_base.major}.{version_base.minor}.0"
    return DeploymentBundle(
        files={
            "values.yaml": yaml.safe_dump(dict(values), sort_keys=False),
            secret_filename: yaml.safe_dump(dict(secret), sort_keys=False),
        },
        commands=_installation_commands(
            release_name, namespace, chart_version_range, secret_filename
        ),
        chart_version_range=chart_version_range,
    )


def _pull_values(
    monitoring: MonitoringSettings, secret_name: str, exposure: PullExposure
) -> dict[str, object]:
    tls_secret_name = "" if isinstance(exposure, IngressExposure) else exposure.tls_secret_name
    return {
        **monitoring_values(monitoring),
        "push": {"enabled": False},
        "pull": {
            "enabled": True,
            "authentication": {
                "enabled": True,
                "existingSecret": {"name": secret_name, "key": "secret"},
            },
            "encryption": {"enabled": bool(tls_secret_name), "existingSecret": tls_secret_name},
        },
        "clusterAggregator": _cluster_aggregator_values(exposure),
    }


def _cluster_aggregator_values(exposure: PullExposure) -> dict[str, object]:
    match exposure:
        case NodePortExposure(port=port):
            return {"service": {"type": "NodePort", "nodePort": port}}
        case LoadBalancerExposure(source_ranges=source_ranges):
            return {
                "service": {"type": "LoadBalancer", "loadBalancerSourceRanges": list(source_ranges)}
            }
        case ClusterIPExposure():
            return {"service": {"type": "ClusterIP"}}
        case IngressExposure(host=host, class_name=class_name, tls_secret_name=tls_secret_name):
            return {
                "service": {"type": "ClusterIP"},
                "ingress": {
                    "enabled": True,
                    "className": class_name,
                    "hosts": [{"host": host, "paths": [{"path": "/", "pathType": "Prefix"}]}],
                    "tls": (
                        [{"hosts": [host], "secretName": tls_secret_name}]
                        if tls_secret_name
                        else []
                    ),
                },
            }


def _secret_manifest(
    secret_name: str, namespace: str, data: Mapping[str, str]
) -> dict[str, object]:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": secret_name, "namespace": namespace},
        "type": "Opaque",
        "data": {
            key: base64.b64encode(value.encode()).decode("ascii") for key, value in data.items()
        },
    }


def _installation_commands(
    release_name: str, namespace: str, chart_version_range: str, secret_filename: str
) -> str:
    return "\n".join(
        [
            (
                f"kubectl create namespace {shlex.quote(namespace)} "
                "--dry-run=client --output=yaml | kubectl apply -f -"
            ),
            f"kubectl apply -f {shlex.quote(secret_filename)}",
            shlex.join(
                [
                    "helm",
                    "upgrade",
                    "--install",
                    release_name,
                    CHART_REFERENCE,
                    "--version",
                    chart_version_range,
                    "--namespace",
                    namespace,
                    "--create-namespace",
                    "--values",
                    "values.yaml",
                ]
            ),
        ]
    )
