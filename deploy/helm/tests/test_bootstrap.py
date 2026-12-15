#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import io
import json
import urllib.request
from pathlib import Path
from typing import TypedDict

import pytest
from deploy.helm.checkmk.files.bootstrap import CheckmkAPI


class Host(TypedDict):
    host_name: str
    attributes: dict[str, object]


class FakeResponse(io.BytesIO):
    def __init__(self, value: object) -> None:
        super().__init__(json.dumps(value).encode())
        self.headers = {"ETag": "etag"}


class FakeServer:
    def __init__(self) -> None:
        self.hosts: dict[str, Host] = {}

    def open(
        self,
        request: urllib.request.Request,
        *,
        timeout: int,  # noqa: ARG002
    ) -> io.BytesIO:
        if request.method == "POST":
            if not isinstance(request.data, bytes):
                raise TypeError("Expected a JSON body encoded as bytes")
            body: Host = json.loads(request.data)
            name = body["host_name"]
            if name in self.hosts:
                raise RuntimeError("Duplicate host")
            self.hosts[name] = body
        return FakeResponse({"value": [{"id": name} for name in self.hosts]})


def test_repeated_inventory_keeps_existing_host_attributes(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    monkeypatch.setattr(urllib.request, "urlopen", server.open)
    api = CheckmkAPI("cmk", "password")
    api.create_host("pod_local_default_example", cluster=False)
    server.hosts["pod_local_default_example"]["attributes"]["alias"] = "User alias"

    CheckmkAPI("cmk", "password").create_host("pod_local_default_example", cluster=False)

    assert server.hosts["pod_local_default_example"]["attributes"]["alias"] == "User alias"


def test_pod_hosts_use_piggyback_without_network_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    monkeypatch.setattr(urllib.request, "urlopen", server.open)

    CheckmkAPI("cmk", "password").create_host("pod_local_default_example", cluster=False)

    assert server.hosts["pod_local_default_example"]["attributes"]["tag_agent"] == "no-agent"


def test_failed_activation_does_not_report_success(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(
        [
            {"value": [{"id": "change"}]},
            {"id": "activation"},
            {"extensions": {"is_running": False}},
            {"value": [{"id": "change"}]},
        ]
    )

    def open_response(request: urllib.request.Request, *, timeout: int) -> io.BytesIO:  # noqa: ARG001
        return FakeResponse(next(responses))

    monkeypatch.setattr(urllib.request, "urlopen", open_response)

    with pytest.raises(RuntimeError, match="Activation finished with pending changes"):
        CheckmkAPI("cmk", "password").activate("cmk")


def test_unattended_inventory_refuses_pending_user_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    from deploy.helm.checkmk.files.bootstrap import synchronize

    monkeypatch.setenv("CMK_SITE_ID", "cmk")
    monkeypatch.setenv("CMK_CLUSTER_NAME", "local")
    monkeypatch.setenv("CMK_PASSWORD", "password")
    monkeypatch.delenv("CMK_API_PASSWORD_FILE", raising=False)

    def pending_response(request: urllib.request.Request, *, timeout: int) -> io.BytesIO:  # noqa: ARG001
        return FakeResponse({"value": [{"id": "user-change"}]})

    monkeypatch.setattr(urllib.request, "urlopen", pending_response)

    with pytest.raises(RuntimeError, match="refusing unattended activation"):
        synchronize()


@pytest.mark.parametrize("value", ['"yesterday"', "NaN", "-1", "true"])
def test_invalid_inventory_state_prevents_pruning(tmp_path: Path, value: str) -> None:
    from deploy.helm.checkmk.files.bootstrap import load_inventory

    state = tmp_path / "state.json"
    state.write_text('{"host": ' + value + "}")

    with pytest.raises(ValueError, match="refusing to prune"):
        load_inventory(state)


def test_active_hosts_are_never_pruned() -> None:
    from deploy.helm.checkmk.files.bootstrap import expired_hosts

    assert expired_hosts({"pod": 0}, {"pod"}, 100000, 1) == []


def test_missing_hosts_keep_their_grace_period() -> None:
    from deploy.helm.checkmk.files.bootstrap import expired_hosts

    assert expired_hosts({"old": 0, "recent": 90000}, set(), 100000, 24) == ["old"]


def test_pruning_can_be_disabled() -> None:
    from deploy.helm.checkmk.files.bootstrap import expired_hosts

    assert expired_hosts({"pod": 0}, set(), 100000, 0) == []
