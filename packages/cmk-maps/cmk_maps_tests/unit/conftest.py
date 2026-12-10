#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Shared fixtures for the Maps daemon unit tests."""

from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from cmk.maps.backend.api.v1 import states
from cmk.maps.backend.connections.base import ConnectionBase
from cmk.maps.backend.core.ratelimit import (
    kept_states_limiter,
    rest_read_limiter,
    ws_connect_limiter,
)
from cmk.maps.backend.services import map_service, state_service
from cmk.utils import paths
from cmk_maps_tests.unit.router_client import AuthDependency, RouterClientFactory


@pytest.fixture
def site_secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty site-internal secret file the daemon reads instead of the site's."""
    secret_file = tmp_path / "site_internal.secret"
    secret_file.write_bytes(b"")
    monkeypatch.setattr(paths, "site_internal_secret_file", secret_file)
    return secret_file


def _returning(value: object) -> Callable[[], object]:
    # Without parameters: FastAPI would read one as a request parameter and copy its default.
    return lambda: value


@pytest.fixture
def router_client() -> Iterator[RouterClientFactory]:
    """Mount one router on a fresh ``FastAPI`` app and return a ``TestClient``.

    This skips the daemon's heavy module-level ``lifespan`` (which requires a
    real Livestatus connection) and isolates the router under test. Pass
    ``overrides`` mapping each guard dependency (e.g. ``deps.get_current_user``,
    ``deps.get_map_owner``) to what it should resolve to, so the per-route auth
    can be set to admin / scoped / view-only without asking a GUI.
    """
    clients: list[TestClient] = []

    def _build(
        router: APIRouter,
        prefix: str,
        *,
        overrides: dict[AuthDependency, object] | None = None,
    ) -> TestClient:
        app = FastAPI()
        app.include_router(router, prefix=prefix)
        for dependency, value in (overrides or {}).items():
            app.dependency_overrides[dependency] = _returning(value)
        client = TestClient(app, raise_server_exceptions=True)
        clients.append(client)
        return client

    yield _build

    for client in clients:
        client.close()


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def _clear_map_caches() -> Iterator[None]:
    """Drop the in-memory map cache and state-snapshot dicts after each test so
    a map registered by one route test cannot bleed into the next."""
    yield
    map_service._CACHE.invalidate()  # noqa: SLF001
    map_service._LINKED.invalidate()  # noqa: SLF001
    map_service._PREVIEWS.invalidate()  # noqa: SLF001
    map_service._SIGNED_VERSIONS.invalidate()  # noqa: SLF001
    state_service._state_snapshots.clear()  # noqa: SLF001
    state_service._grid_members.invalidate()  # noqa: SLF001
    state_service._failing_grids.invalidate()  # noqa: SLF001
    state_service._warned_grids.invalidate()  # noqa: SLF001
    states._fetched.invalidate()  # noqa: SLF001
    states._topologies.invalidate()  # noqa: SLF001
    state_service._shown_grids.invalidate()  # noqa: SLF001
    state_service._grid_rollup_states.invalidate()  # noqa: SLF001
    state_service._warned_radars.invalidate()  # noqa: SLF001
    state_service._primary_hosts.invalidate()  # noqa: SLF001
    state_service._timing_snapshots.clear()  # noqa: SLF001
    state_service._folder_tree_snapshots.clear()  # noqa: SLF001
    state_service._topology_snapshots.clear()  # noqa: SLF001
    state_service._topology_timing_snapshots.clear()  # noqa: SLF001
    # Module-level rate-limiter singletons: reset so one test's request count
    # can't push another over the per-user/-IP budget.
    rest_read_limiter._calls.clear()  # noqa: SLF001
    kept_states_limiter._calls.clear()  # noqa: SLF001
    ws_connect_limiter._calls.clear()  # noqa: SLF001


@pytest.fixture
def mock_connection() -> MagicMock:
    """A fully stubbed ``ConnectionBase`` with every async method defaulted.

    Every coroutine method on the abstract base is pre-stubbed as an
    ``AsyncMock`` with an empty/neutral default so any test can register the
    connection and override just the methods it cares about. ``spec`` keeps the
    mock honest: a typo on a non-existent method raises instead of silently
    returning a new mock.
    """
    connection = MagicMock(spec=ConnectionBase)
    connection.connection_id = "mock_connection"
    connection.is_available = AsyncMock(return_value=True)
    connection.dead_sites = MagicMock(return_value=[])

    connection.get_host_state = AsyncMock()
    connection.get_service_state = AsyncMock()
    connection.get_host_hard_state = AsyncMock()
    connection.get_service_hard_state = AsyncMock()
    connection.get_hostgroup_states = AsyncMock()
    connection.get_servicegroup_states = AsyncMock()

    connection.get_hosts_states = AsyncMock(return_value={})
    connection.get_services_states = AsyncMock(return_value={})
    connection.get_all_hosts_states = AsyncMock(return_value={})
    connection.get_all_services_states = AsyncMock(return_value={})
    connection.get_hosts_services_batch = AsyncMock(return_value={})
    connection.get_host_services = AsyncMock(return_value=[])
    connection.get_services_summary = AsyncMock(return_value={})
    connection.get_hosts_services_summaries = AsyncMock(return_value=None)

    connection.get_group_members = AsyncMock(return_value=[])

    connection.get_dyngroup_state = AsyncMock(
        return_value=None,
    )
    connection.get_hosts_bundle_state = AsyncMock(return_value=None)

    connection.get_hosts_with_geo = AsyncMock(return_value=[])
    connection.get_filter_members = AsyncMock(return_value={})

    connection.get_folder_tree = AsyncMock()
    connection.search_services = AsyncMock(return_value=[])

    connection.get_host_details = AsyncMock(return_value=None)
    connection.get_service_details = AsyncMock(return_value=None)

    connection.get_topology = AsyncMock(return_value=[])

    connection.get_metric_history = AsyncMock()

    return connection
