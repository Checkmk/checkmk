#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="type-arg"

import datetime

import pydantic
import pytest
from kubernetes import client
from pydantic import ConfigDict

from cmk.plugins.kube.from_json.node import _metadata_no_namespace_from_json, JSONNodeMetaData
from cmk.plugins.kube.schemata import api
from cmk_plugins_tests.cmk.plugins.kube.agent_kubernetes.utils import FakeResponse


class NodeConditions(pydantic.RootModel):
    model_config = ConfigDict(from_attributes=True)

    root: list[api.NodeCondition] | None


class TestAPINode:
    def test_parse_metadata(self) -> None:
        labels = {
            "beta.kubernetes.io/arch": "amd64",
            "beta.kubernetes.io/os": "linux",
            "kubernetes.io/arch": "amd64",
            "kubernetes.io/hostname": "k8",
            "kubernetes.io/os": "linux",
            "node-role.kubernetes.io/master": "",
        }
        annotations = {
            "kubectl.kubernetes.io/last-applied-configuration": '{"apiVersion":"v1","kind":"Node","metadata":{"annotations":{},"name":"minikube"}}\n',
            "node.alpha.kubernetes.io/ttl": "0",
            "volumes.kubernetes.io/controller-managed-attach-detach": "true",
        }

        node_raw_metadata = {
            "name": "k8",
            "creationTimestamp": "2021-05-04T09:01:13Z",
            "uid": "42c82288-5524-49cb-af75-065e73fedc88",
            "labels": labels,
            "annotations": annotations,
        }
        metadata = _metadata_no_namespace_from_json(node_raw_metadata)  # type: ignore[arg-type]
        assert metadata.name == "k8"
        assert metadata.labels
        assert metadata.annotations == {
            "node.alpha.kubernetes.io/ttl": "0",
            "volumes.kubernetes.io/controller-managed-attach-detach": "true",
        }

    def test_parse_metadata_missing_annotations_and_labels(self) -> None:
        node_raw_metadata = JSONNodeMetaData(
            name=api.NodeName("k8"),
            creationTimestamp="2021-05-04T09:01:13Z",
            labels={},
            annotations={},
        )
        metadata = _metadata_no_namespace_from_json(node_raw_metadata)
        assert metadata.labels == {}
        assert metadata.annotations == {}

    def test_parse_metadata_datetime(self) -> None:
        now = datetime.datetime(2021, 10, 11, 13, 53, 10, tzinfo=datetime.UTC)
        node_raw_metadata = JSONNodeMetaData(
            name=api.NodeName("unittest"),
            creationTimestamp=now,  # type: ignore[typeddict-item] # FIXME (or EXPLAINME)
            labels={},
            annotations={},
        )
        metadata = _metadata_no_namespace_from_json(node_raw_metadata)
        assert metadata.creation_timestamp == now.timestamp()

    @pytest.mark.usefixtures("dummy_host")
    def test_parse_node_info(
        self,
        core_client: client.CoreV1Api,  # type: ignore[name-defined]
    ) -> None:
        node_info = {
            "machineID": "abd0bd9c2f234af099e849787da63620",
            "systemUUID": "e2902c84-10c9-4d81-b52b-85a27d62b7ca",
            "bootID": "04bae495-8ea7-4230-9bf0-9ce841201c0c",
            "kernelVersion": "5.4.0-88-generic",
            "osImage": "Ubuntu 20.04.3 LTS",
            "containerRuntimeVersion": "docker://20.10.7",
            "kubeletVersion": "v1.21.7",
            "kubeProxyVersion": "v1.21.7",
            "operatingSystem": "linux",
            "architecture": "amd64",
        }

        client_node_info = core_client.api_client.deserialize(
            FakeResponse(node_info), "V1NodeSystemInfo"
        )
        parsed_node_info = api.NodeInfo.model_validate(client_node_info)
        assert isinstance(parsed_node_info, api.NodeInfo)
        assert parsed_node_info.kernel_version == "5.4.0-88-generic"
        assert parsed_node_info.os_image == "Ubuntu 20.04.3 LTS"

    @pytest.mark.usefixtures("dummy_host")
    def test_parse_conditions(
        self,
        core_client: client.CoreV1Api,  # type: ignore[name-defined]
    ) -> None:
        node_with_conditions = {
            "status": {
                "conditions": [
                    {
                        "lastHeartbeatTime": "2019-09-20T19:32:50Z",
                        "lastTransitionTime": "2019-07-09T16:17:29Z",
                        "message": "kubelet has no disk pressure",
                        "reason": "KubeletHasNoDiskPressure",
                        "status": "False",
                        "type": "DiskPressure",
                    },
                    {
                        "lastHeartbeatTime": "2019-09-20T19:32:50Z",
                        "lastTransitionTime": "2019-07-09T16:17:29Z",
                        "message": "kubelet has sufficient memory available",
                        "reason": "KubeletHasSufficientMemory",
                        "status": "False",
                        "type": "MemoryPressure",
                    },
                    {
                        "lastHeartbeatTime": "2019-07-09T16:17:47Z",
                        "lastTransitionTime": "2019-07-09T16:17:47Z",
                        "message": "RouteController created a route",
                        "reason": "RouteCreated",
                        "status": "False",
                        "type": "NetworkUnavailable",
                    },
                    {
                        "lastHeartbeatTime": "2019-09-20T19:32:50Z",
                        "lastTransitionTime": "2019-07-09T16:17:29Z",
                        "message": "kubelet has sufficient PID available",
                        "reason": "KubeletHasSufficientPID",
                        "status": "False",
                        "type": "PIDPressure",
                    },
                    {
                        "lastHeartbeatTime": "2019-09-20T19:32:50Z",
                        "lastTransitionTime": "2019-07-09T16:17:49Z",
                        "message": "kubelet is posting ready status. AppArmor enabled",
                        "reason": "KubeletReady",
                        "status": "True",
                        "type": "Ready",
                    },
                ],
            },
        }

        node = core_client.api_client.deserialize(FakeResponse(node_with_conditions), "V1Node")
        conditions = NodeConditions.model_validate(node.status.conditions).root
        assert conditions is not None
        assert len(conditions) == 5
        assert any(c.type_ == "DiskPressure" for c in conditions)
        assert [c.status for c in conditions if c.type_ == "Ready"] == [api.ConditionStatus.TRUE]

    @pytest.mark.usefixtures("dummy_host")
    def test_parse_conditions_no_status(
        self,
        core_client: client.CoreV1Api,  # type: ignore[name-defined]
    ) -> None:
        node_with_conditions: dict = {"status": {}}
        node = core_client.api_client.deserialize(FakeResponse(node_with_conditions), "V1Node")
        conditions = NodeConditions.model_validate(node.status.conditions).root
        assert conditions is None

    @pytest.mark.usefixtures("dummy_host")
    def test_parse_conditions_no_conditions(
        self,
        core_client: client.CoreV1Api,  # type: ignore[name-defined]
    ) -> None:
        node_with_conditions: dict = {"status": {"conditions": []}}
        node = core_client.api_client.deserialize(FakeResponse(node_with_conditions), "V1Node")
        conditions = NodeConditions.model_validate(node.status.conditions).root
        assert conditions == []
