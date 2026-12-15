#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import os
import subprocess
from pathlib import Path
from typing import TypedDict

import pytest
import yaml


class Metadata(TypedDict):
    name: str
    labels: dict[str, str]
    annotations: dict[str, str]


class Permissions(TypedDict):
    verbs: list[str]
    resources: list[str]


class Manifest(TypedDict, total=False):
    kind: str
    metadata: Metadata
    automountServiceAccountToken: bool
    rules: list[Permissions]


CHART = Path(__file__).resolve().parents[1] / "checkmk"
HELM = str(Path(os.environ["HELM"]).resolve())


def render(*options: str, namespace: str = "monitoring") -> list[Manifest]:
    result = subprocess.run(
        [
            HELM,
            "template",
            "example",
            str(CHART),
            "--namespace",
            namespace,
            "--set",
            "admin.existingSecret=admin",
            *options,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


def test_claim_requests_retention_on_uninstall() -> None:
    documents = render()

    claim = next(document for document in documents if document["kind"] == "PersistentVolumeClaim")

    assert claim["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"


def test_existing_claim_does_not_create_another_volume() -> None:
    documents = render("--set", "persistence.existingClaim=existing")

    assert "PersistentVolumeClaim" not in {document["kind"] for document in documents}


def test_monitoring_can_be_disabled_without_cluster_permissions() -> None:
    documents = render("--set", "monitoring.enabled=false")

    assert not {"ClusterRole", "ClusterRoleBinding"} & {document["kind"] for document in documents}


def test_disabled_monitoring_does_not_mount_an_api_token() -> None:
    documents = render("--set", "monitoring.enabled=false")

    account = next(document for document in documents if document["kind"] == "ServiceAccount")

    assert account["automountServiceAccountToken"] is False


def test_monitoring_cannot_read_secrets_or_modify_cluster_objects() -> None:
    documents = render()

    role = next(document for document in documents if document["kind"] == "ClusterRole")

    assert all(
        set(rule["verbs"]) <= {"get", "list"}
        and not {"secrets", "*"} & set(rule.get("resources", []))
        for rule in role["rules"]
    )


def test_instances_in_different_namespaces_have_distinct_cluster_roles() -> None:
    documents = render()
    other_documents = render(namespace="other-monitoring")

    role = next(document for document in documents if document["kind"] == "ClusterRole")
    other_role = next(document for document in other_documents if document["kind"] == "ClusterRole")

    assert role["metadata"]["name"] != other_role["metadata"]["name"]


@pytest.mark.parametrize("site", ["../escape", "bad-name", "", "x" * 17])
def test_invalid_site_is_rejected(site: str) -> None:
    result = subprocess.run(
        [
            HELM,
            "template",
            "example",
            str(CHART),
            "--set",
            "admin.existingSecret=admin",
            "--set-string",
            f"site={site}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0 and "site" in result.stderr


def test_password_must_come_from_an_existing_secret() -> None:
    result = subprocess.run(
        [HELM, "template", "example", str(CHART)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0 and "admin.existingSecret is required" in result.stderr


def test_helm_test_keeps_pod_available_for_log_collection() -> None:
    documents = render()

    pod = next(document for document in documents if document["kind"] == "Pod")

    assert pod["metadata"]["annotations"]["helm.sh/hook-delete-policy"] == "before-hook-creation"


def test_production_requires_tls_ingress() -> None:
    result = subprocess.run(
        [
            HELM,
            "template",
            "example",
            str(CHART),
            "--set",
            "admin.existingSecret=admin",
            "--set",
            "deploymentMode=production",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0 and "production requires ingress" in result.stderr


def test_production_overlay_renders_ingress_and_network_policy() -> None:
    documents = render(
        "--set",
        "deploymentMode=production",
        "--set",
        "ingress.enabled=true",
        "--set",
        "ingress.host=checkmk.example.com",
        "--set",
        "ingress.className=nginx",
        "--set",
        "ingress.tlsSecret=checkmk-tls",
        "--set",
        "networkPolicy.enabled=true",
    )

    assert {"Ingress", "NetworkPolicy"} <= {document["kind"] for document in documents}


def test_helm_test_cannot_receive_server_service_traffic() -> None:
    documents = render()

    pod = next(document for document in documents if document["kind"] == "Pod")

    assert pod["metadata"]["labels"]["app.kubernetes.io/name"] != "checkmk"
