#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Request-layer tests for the map router endpoints (``api/v1/maps``).

The daemon owns ``register`` and the background upload/delete; map CRUD and
legacy .cfg parsing live GUI-side (the visuals store and
``cmk.maps.gui._cfg_import``).
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Literal, override

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cmk.crypto.secrets import Secret
from cmk.maps.backend.api.v1 import deps, maps, states
from cmk.maps.backend.connections.base import GeoHost, MonitoringScope
from cmk.maps.backend.core.auth import Principal
from cmk.maps.backend.core.ratelimit import rest_read_limiter
from cmk.maps.backend.core.sse import manager, Subscriber
from cmk.maps.backend.schemas.map import GeoView, MapConfig, MapElement, RadarView
from cmk.maps.backend.schemas.state import ObjectState
from cmk.maps.backend.services import map_service, state_service
from cmk.maps.shared.map_payload import BUNDLE_HOSTS_MAX
from cmk.maps.shared.map_signature import MAP_SIG_CONTEXT, MAP_WITHDRAWN_CONTEXT, sign_config
from cmk_maps_tests.unit.fake_connection import FakeConnection
from cmk_maps_tests.unit.fake_links import FakeLinkGui
from cmk_maps_tests.unit.router_client import AuthDependency, RouterClientFactory

ADMIN_PRINCIPAL = Principal(name="admin", may_edit=True, configure=True, see_all=True)


def _client(
    router_client: RouterClientFactory,
    user: Principal,
    *,
    owner: str | None,
    gui: FakeLinkGui | None = None,
) -> TestClient:
    """A client for ``user``, to whom the GUI names ``owner`` for every map name."""
    return router_client(
        maps.router,
        "/api/v1/maps",
        overrides={
            deps.get_current_user: user,
            deps.get_map_owner: owner,
            deps.get_gui_auth: gui or FakeLinkGui(),
        },
    )


def test_register_unsigned_own_is_kept_as_the_owners_preview(
    router_client: RouterClientFactory,
) -> None:
    saved = MapConfig(name="streamed", alias="Saved")
    map_service.register_map(ADMIN_PRINCIPAL.name, saved)
    client = _client(router_client, ADMIN_PRINCIPAL, owner=ADMIN_PRINCIPAL.name)
    resp = client.post(
        "/api/v1/maps/streamed/register",
        json={"config": {"name": "streamed", "alias": "Streamed"}},
    )
    assert resp.status_code == HTTPStatus.OK
    assert map_service.get_map(ADMIN_PRINCIPAL.name, "streamed") is saved
    preview = map_service.get_preview(ADMIN_PRINCIPAL.name, "streamed")
    assert preview is not None and preview.alias == "Streamed"


def test_the_owner_opening_the_map_ends_the_preview(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    map_service.register_preview("admin", MapConfig(name="streamed", alias="unsaved"))
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")

    _register_signed(client, "v2", saved=False)

    assert map_service.get_preview("admin", "streamed") is None


def test_a_viewer_opening_the_map_leaves_the_owners_preview(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    map_service.register_preview("admin", MapConfig(name="streamed", alias="unsaved"))
    client = _client(router_client, Principal(name="bob"), owner="admin")

    _register_signed(client, "v2", saved=False)

    assert map_service.get_preview("admin", "streamed") is not None


def test_register_with_the_read_budget_spent_still_keeps_the_preview(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner=ADMIN_PRINCIPAL.name)
    for _ in range(rest_read_limiter._max):  # noqa: SLF001
        rest_read_limiter.record(ADMIN_PRINCIPAL.name)
    resp = client.post(
        "/api/v1/maps/streamed/register",
        json={"config": {"name": "streamed", "alias": "Streamed"}},
    )
    assert resp.status_code == HTTPStatus.TOO_MANY_REQUESTS
    assert map_service.get_preview(ADMIN_PRINCIPAL.name, "streamed") is not None


def test_register_answers_with_the_states_the_caller_may_see(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, Principal(name="bob", may_edit=True), owner="bob")
    spy = _AuthScopeSpyConnection()
    state_service.register_connection("spy", spy)
    try:
        resp = client.post(
            "/api/v1/maps/mine/register",
            json={
                "config": {
                    "name": "mine",
                    "alias": "Mine",
                    "connection_id": "spy",
                    "objects": [{"id": "host:h1", "type": "host", "host_name": "localhost"}],
                }
            },
        )
    finally:
        state_service.unregister_connection("spy")

    assert resp.status_code == HTTPStatus.OK
    assert [state["object_id"] for state in resp.json()["states"]] == ["host:h1"]
    assert spy.hosts_query_auth_user == "bob"


def test_register_keeps_the_saved_view_of_a_previewed_map(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner=ADMIN_PRINCIPAL.name)
    resp = client.post(
        "/api/v1/maps/radar/register",
        params={"radar_filter": "all_hosts", "radar_filter_value": ""},
        json={
            "config": {
                "name": "radar",
                "alias": "Radar",
                "view": {"type": "radar", "filter": "hostgroup", "filter_value": "web"},
            }
        },
    )

    assert resp.status_code == HTTPStatus.OK
    cached = map_service.get_preview(ADMIN_PRINCIPAL.name, "radar")
    assert cached is not None
    assert isinstance(cached.view, RadarView)
    assert cached.view.filter == "hostgroup"


def test_register_unsigned_for_a_map_the_user_does_not_see_is_404(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner=None)
    resp = client.post(
        "/api/v1/maps/gone/register",
        json={"config": {"name": "gone", "alias": "Gone"}},
    )
    assert resp.status_code == HTTPStatus.NOT_FOUND
    assert map_service.get_map(ADMIN_PRINCIPAL.name, "gone") is None


def test_register_unsigned_foreign_rejected(router_client: RouterClientFactory) -> None:
    client = _client(router_client, Principal(name="bob", may_edit=True), owner="alice")
    resp = client.post(
        "/api/v1/maps/shared/register",
        json={"config": {"name": "shared", "alias": "Shared"}},
    )
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert map_service.get_map("alice", "shared") is None
    assert map_service.get_map("bob", "shared") is None


def test_register_unsigned_without_edit_grant_rejected(
    router_client: RouterClientFactory,
) -> None:
    # The unsigned path is the editor preview, so it needs the edit grant. A
    # read-only user must not be able to hand the daemon a config to poll.
    client = _client(router_client, Principal(name="carol", may_edit=False), owner="carol")
    resp = client.post(
        "/api/v1/maps/unowned/register",
        json={"config": {"name": "unowned", "alias": "Unowned"}},
    )
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert map_service.get_map("carol", "unowned") is None


def test_register_unsigned_name_mismatch_rejected(router_client: RouterClientFactory) -> None:
    client = _client(router_client, Principal(name="alice", may_edit=True), owner="alice")
    resp = client.post(
        "/api/v1/maps/mine/register",
        json={"config": {"name": "other", "alias": "Other"}},
    )
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert map_service.get_map("alice", "other") is None


def test_register_missing_config_is_422(router_client: RouterClientFactory) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner=None)
    resp = client.post("/api/v1/maps/streamed/register", json={})
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_register_signed_for_a_map_the_user_does_not_see_is_404(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner=None)
    resp = client.post(
        "/api/v1/maps/secret/register", json={"config_b64": "irrelevant", "sig": "irrelevant"}
    )
    assert resp.status_code == HTTPStatus.NOT_FOUND


def test_register_signed_invalid_config_is_422_not_500(
    router_client: RouterClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The GUI store can persist a value this schema rejects (e.g. an object_filter
    # without a ``Filter:`` header). When that map is later signed and registered,
    # the manual model_validate must surface a 422 rather than crashing into the
    # daemon's generic 500 handler and writing a crash report on every load.
    monkeypatch.setattr(
        maps,
        "verify_map_config",
        lambda *_args, **_kwargs: {
            "name": "streamed",
            "alias": "Streamed",
            "objects": [{"id": "dg", "type": "dyngroup", "object_filter": "host_name ~ srv"}],
        },
    )
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    resp = client.post(
        "/api/v1/maps/streamed/register", json={"config_b64": "irrelevant", "sig": "irrelevant"}
    )
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


_SECRET = Secret(b"0123456789abcdef0123456789abcdef")


def _register_signed(client: TestClient, alias: str, *, saved: bool = True) -> None:
    signed = sign_config({"name": "streamed", "alias": alias}, _SECRET.hmac, owner="admin")
    resp = client.post("/api/v1/maps/streamed/register", json={**signed, "saved": saved})
    assert resp.status_code == HTTPStatus.OK


def _empty(_secret_file: Path) -> None:
    """omd has truncated the file and not yet written the secret."""


def _half_written(secret_file: Path) -> None:
    secret_file.write_bytes(_SECRET.reveal()[:16])


@pytest.mark.parametrize(
    "left_as", [_empty, _half_written, Path.unlink], ids=["empty", "half written", "missing"]
)
def test_a_map_is_not_registered_without_a_readable_secret(
    router_client: RouterClientFactory, site_secret_file: Path, left_as: Callable[[Path], None]
) -> None:
    left_as(site_secret_file)
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    signed = sign_config({"name": "streamed"}, _SECRET.hmac, owner="admin")

    resp = client.post("/api/v1/maps/streamed/register", json={**signed, "saved": True})

    assert resp.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert map_service.get_map("admin", "streamed") is None


def _saved_events(sub: Subscriber) -> list[dict[str, str]]:
    events = []
    while not sub.queue.empty():
        event = sub.queue.get_nowait()
        if event.event == "map_saved":
            events.append(json.loads(event.raw_data or ""))
    return events


def test_open_views_hear_which_version_an_editor_registers(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        _register_signed(client, "v2")
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    signed = sign_config({"name": "streamed", "alias": "v2"}, _SECRET.hmac, owner="admin")
    assert _saved_events(sub) == [{"type": "map_saved", "map": "streamed", "sig": signed["sig"]}]


def test_a_save_registered_without_states_tells_the_open_views_and_answers_none(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    signed = sign_config({"name": "streamed", "alias": "v2"}, _SECRET.hmac, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        resp = client.post("/api/v1/maps/streamed/saved", json=signed)
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert (resp.status_code, resp.content) == (HTTPStatus.NO_CONTENT, b"")
    assert _saved_events(sub) == [{"type": "map_saved", "map": "streamed", "sig": signed["sig"]}]


def _withdraw(client: TestClient, *, at: float, context: bytes = MAP_WITHDRAWN_CONTEXT) -> int:
    notice = sign_config(
        {"name": "streamed", "at": at, "deleted": True},
        _SECRET.hmac,
        owner="admin",
        context=context,
    )
    return client.post(
        "/api/v1/maps/streamed/withdrawn", json={"owner": "admin", **notice}
    ).status_code


@pytest.mark.usefixtures("site_secret_file")
def test_a_notice_is_not_judged_without_a_readable_secret(
    router_client: RouterClientFactory,
) -> None:
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")

    assert _withdraw(client, at=time.time()) == HTTPStatus.SERVICE_UNAVAILABLE


def _withdraw_while_streamed(client: TestClient) -> Subscriber:
    _register_signed(client, "v1")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        assert _withdraw(client, at=time.time()) == HTTPStatus.NO_CONTENT
    finally:
        manager.unsubscribe("admin\x00streamed", sub)
    return sub


def test_a_withdrawn_map_has_its_owner_resolved_anew(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    gui = FakeLinkGui()
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin", gui=gui)

    _withdraw_while_streamed(client)

    assert gui.forgotten == ["streamed"]


def test_a_withdrawn_map_ends_its_streams(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")

    sub = _withdraw_while_streamed(client)

    with pytest.raises(asyncio.QueueShutDown):
        sub.queue.get_nowait()


def test_a_withdrawn_map_is_no_longer_held(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")

    _withdraw_while_streamed(client)

    assert map_service.get_map("admin", "streamed") is None


@pytest.mark.parametrize(
    "at, context",
    [
        pytest.param(time.time(), MAP_SIG_CONTEXT, id="saved-config signature"),
        pytest.param(time.time() - 3600, MAP_WITHDRAWN_CONTEXT, id="stale notice"),
    ],
)
def test_a_notice_the_gui_did_not_just_send_ends_no_stream(
    router_client: RouterClientFactory, site_secret_file: Path, at: float, context: bytes
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        status = _withdraw(client, at=at, context=context)
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert status == HTTPStatus.FORBIDDEN
    with pytest.raises(asyncio.QueueEmpty):
        sub.queue.get_nowait()


def test_opening_a_map_tells_no_view(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        _register_signed(client, "v2", saved=False)
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert _saved_events(sub) == []


def test_an_editor_past_the_read_budget_tells_no_view(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    for _ in range(rest_read_limiter._max):  # noqa: SLF001
        rest_read_limiter.record(ADMIN_PRINCIPAL.name)
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        signed = sign_config({"name": "streamed", "alias": "v2"}, _SECRET.hmac, owner="admin")
        client.post("/api/v1/maps/streamed/register", json={**signed, "saved": True})
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert _saved_events(sub) == []


@pytest.mark.parametrize(
    "viewer",
    [
        pytest.param(Principal(name="viewer", see_all=True), id="read-only"),
        pytest.param(Principal(name="viewer", may_edit=True, see_all=True), id="editing own maps"),
    ],
)
def test_a_viewer_registering_another_version_tells_no_view(
    router_client: RouterClientFactory, site_secret_file: Path, viewer: Principal
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, viewer, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        _register_signed(client, "v1")
        _register_signed(client, "v2")
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert _saved_events(sub) == []


def test_open_views_hear_which_version_an_admin_saved_of_another_users_map(
    router_client: RouterClientFactory, site_secret_file: Path
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    other_admin = Principal(name="root", may_edit=True, may_edit_foreign=True, see_all=True)
    client = _client(router_client, other_admin, owner="admin")
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        _register_signed(client, "v2")
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    signed = sign_config({"name": "streamed", "alias": "v2"}, _SECRET.hmac, owner="admin")
    assert _saved_events(sub) == [{"type": "map_saved", "map": "streamed", "sig": signed["sig"]}]


class _AuthScopeSpyConnection(FakeConnection):
    """Records the auth_user active when the geo-host and host-state queries run."""

    connection_id = "spy"

    def __init__(self, geo_hosts: list[GeoHost] | None = None) -> None:
        self.geo_query_auth_user: str | None = "NOT_CALLED"
        self.hosts_query_auth_user: str | None = "NOT_CALLED"
        self._active_auth_user: str | None = None
        self._geo_hosts = geo_hosts or []

    @asynccontextmanager
    @override
    async def with_monitoring_scope(self, scope: MonitoringScope) -> AsyncIterator[None]:
        self._active_auth_user = scope.auth_user
        try:
            yield
        finally:
            self._active_auth_user = None

    @override
    async def get_hosts_with_geo(
        self, *, group_type: str | None = None, group_name: str | None = None
    ) -> list[GeoHost]:
        self.geo_query_auth_user = self._active_auth_user
        return self._geo_hosts

    @override
    async def get_hosts_states(
        self, hostnames: list[str], only_hard: bool = False, *, with_labels: bool = False
    ) -> dict[str, ObjectState]:
        self.hosts_query_auth_user = self._active_auth_user
        return await super().get_hosts_states(hostnames, only_hard, with_labels=with_labels)


class _CountingConnection(FakeConnection):
    connection_id = "counting"

    def __init__(self) -> None:
        self.host_queries = 0

    @override
    async def get_hosts_states(
        self, hostnames: list[str], only_hard: bool = False, *, with_labels: bool = False
    ) -> dict[str, ObjectState]:
        self.host_queries += 1
        return await super().get_hosts_states(hostnames, only_hard, with_labels=with_labels)


def test_a_poll_after_the_map_was_registered_anew_asks_livestatus_again(
    router_client: RouterClientFactory,
) -> None:
    counting = _CountingConnection()
    state_service.register_connection("counting", counting)
    overrides: dict[AuthDependency, object] = {
        deps.get_current_user: ADMIN_PRINCIPAL,
        deps.get_map_owner: ADMIN_PRINCIPAL.name,
        deps.get_gui_auth: FakeLinkGui(),
    }
    maps_client = router_client(maps.router, "/api/v1/maps", overrides=overrides)
    states_client = router_client(states.router, "/api/v1", overrides=overrides)
    config = {
        "name": "polled",
        "connection_id": "counting",
        "objects": [{"id": "host:h1", "type": "host", "host_name": "localhost"}],
    }
    try:
        for alias in ("v1", "v2"):
            registered = maps_client.post(
                "/api/v1/maps/polled/register", json={"config": {**config, "alias": alias}}
            )
            assert registered.status_code == HTTPStatus.OK
            assert states_client.get("/api/v1/maps/polled/states").status_code == HTTPStatus.OK
    finally:
        state_service.unregister_connection("counting")

    # Each register answers with states of its own, and each first poll after it.
    assert counting.host_queries == 4


class _HeldConnection(FakeConnection):
    connection_id = "held"

    def __init__(self) -> None:
        self.hold_next = False
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    @override
    async def get_hosts_states(
        self, hostnames: list[str], only_hard: bool = False, *, with_labels: bool = False
    ) -> dict[str, ObjectState]:
        if self.hold_next:
            self.hold_next = False
            self.held.set()
            await self.release.wait()
        return await super().get_hosts_states(hostnames, only_hard, with_labels=with_labels)


def test_a_poll_after_the_map_was_registered_shows_it_although_an_older_poll_ended_later() -> None:
    held = _HeldConnection()
    gui = FakeLinkGui()
    state_service.register_connection("held", held)
    app = FastAPI()
    app.include_router(maps.router, prefix="/api/v1/maps")
    app.include_router(states.router, prefix="/api/v1")
    app.dependency_overrides.update(
        {
            deps.get_current_user: lambda: ADMIN_PRINCIPAL,
            deps.get_map_owner: lambda: ADMIN_PRINCIPAL.name,
            deps.get_gui_auth: lambda: gui,
        }
    )

    def _config(host_object: str) -> dict[str, object]:
        return {
            "name": "polled",
            "connection_id": "held",
            "objects": [{"id": host_object, "type": "host", "host_name": "localhost"}],
        }

    async def _poll_across_a_register() -> list[str]:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url="http://test"
        ) as client:
            registered = await client.post(
                "/api/v1/maps/polled/register", json={"config": _config("host:old")}
            )
            assert registered.status_code == HTTPStatus.OK
            held.hold_next = True
            older = asyncio.ensure_future(client.get("/api/v1/maps/polled/states"))
            await held.held.wait()
            await client.post("/api/v1/maps/polled/register", json={"config": _config("host:new")})
            held.release.set()
            await older
            later = await client.get("/api/v1/maps/polled/states")
            return [state["object_id"] for state in later.json()["states"]]

    try:
        assert asyncio.run(_poll_across_a_register()) == ["host:new"]
    finally:
        state_service.unregister_connection("held")


def test_auto_objects_scopes_geo_query_to_auth_user(
    router_client: RouterClientFactory,
) -> None:
    # A non-see-all user must not enumerate every geo host in the site: the
    # underlying Livestatus query has to run inside their AuthUser scope, not
    # unscoped.
    spy = _AuthScopeSpyConnection()
    state_service.register_connection("spy", spy)
    scoped = Principal(name="bob", may_edit=True, see_all=False)  # auth_user == "bob"
    map_service.register_map(
        "bob",
        MapConfig(name="world", connection_id="spy", view=GeoView(auto_source="all_hosts")),
    )
    client = _client(router_client, scoped, owner="bob")
    try:
        resp = client.get("/api/v1/maps/world/auto-objects")
        assert resp.status_code == HTTPStatus.OK
        assert spy.geo_query_auth_user == "bob"
    finally:
        state_service.unregister_connection("spy")


@pytest.mark.parametrize("route", ["auto-objects", "bundle-members?object_id=b"])
def test_geo_map_lookups_count_against_the_read_budget(
    router_client: RouterClientFactory, route: str
) -> None:
    map_service.register_map(
        "bob",
        MapConfig(name="world", connection_id="live_1", view=GeoView(auto_source="all_hosts")),
    )
    client = _client(router_client, Principal(name="bob"), owner="bob")
    for _ in range(rest_read_limiter._max):  # noqa: SLF001
        rest_read_limiter.record("bob")

    resp = client.get(f"/api/v1/maps/world/{route}")

    assert resp.status_code == HTTPStatus.TOO_MANY_REQUESTS


@pytest.mark.parametrize("route", ["auto-objects", "bundle-members?object_id=b"])
def test_geo_map_lookups_are_404_for_a_map_the_user_does_not_see(
    router_client: RouterClientFactory, route: str
) -> None:
    map_service.register_map(
        "alice",
        MapConfig(name="world", connection_id="live_1", view=GeoView(auto_source="all_hosts")),
    )
    client = _client(router_client, Principal(name="bob"), owner=None)

    resp = client.get(f"/api/v1/maps/world/{route}")

    assert resp.status_code == HTTPStatus.NOT_FOUND


def _geo_host(name: str, lat: float = 47.5, lng: float = 9.5) -> GeoHost:
    return {"name": name, "alias": name, "lat": lat, "lng": lng}


type _BundleKind = Literal["static", "location"]


def _bundle_map(kind: _BundleKind, hosts: list[str]) -> MapConfig:
    return MapConfig(
        name="world",
        connection_id="spy",
        view=GeoView(auto_source="all_hosts"),
        objects=[
            MapElement(
                id="b",
                type="dyngroup",
                object_types="host",
                bundle_kind=kind,
                bundle_hosts=hosts,
                lat=47.5,
                lng=9.5,
            ),
            MapElement(id="h", type="host", host_name="web-01"),
        ],
    )


@pytest.mark.parametrize(
    ("kind", "members"),
    [
        pytest.param("location", ["db-01", "web-01", "web-02"], id="location"),
        pytest.param("static", ["web-01", "web-02"], id="static"),
    ],
)
def test_bundle_members_are_the_hosts_its_state_covers(
    router_client: RouterClientFactory, kind: _BundleKind, members: list[str]
) -> None:
    spy = _AuthScopeSpyConnection([_geo_host("db-01"), _geo_host("far-01", lat=1.0)])
    state_service.register_connection("spy", spy)
    map_service.register_map("bob", _bundle_map(kind, ["web-01", "web-02"]))
    client = _client(router_client, Principal(name="bob"), owner="bob")
    try:
        resp = client.get("/api/v1/maps/world/bundle-members", params={"object_id": "b"})
    finally:
        state_service.unregister_connection("spy")

    assert resp.status_code == HTTPStatus.OK
    assert resp.json() == {"hosts": members, "total": len(members)}


def test_bundle_members_resolve_in_the_viewers_scope(
    router_client: RouterClientFactory,
) -> None:
    spy = _AuthScopeSpyConnection()
    state_service.register_connection("spy", spy)
    map_service.register_map("bob", _bundle_map("location", ["web-01"]))
    scoped = Principal(name="bob", may_edit=True, see_all=False)
    client = _client(router_client, scoped, owner="bob")
    try:
        client.get("/api/v1/maps/world/bundle-members", params={"object_id": "b"})
    finally:
        state_service.unregister_connection("spy")

    assert spy.geo_query_auth_user == "bob"


def test_bundle_members_list_at_most_the_bundle_limit(
    router_client: RouterClientFactory,
) -> None:
    joined = [_geo_host(f"h{i:04}") for i in range(BUNDLE_HOSTS_MAX + 1)]
    state_service.register_connection("spy", _AuthScopeSpyConnection(joined))
    map_service.register_map("bob", _bundle_map("location", []))
    client = _client(router_client, Principal(name="bob"), owner="bob")
    try:
        resp = client.get("/api/v1/maps/world/bundle-members", params={"object_id": "b"})
    finally:
        state_service.unregister_connection("spy")

    body = resp.json()
    assert (len(body["hosts"]), body["total"]) == (BUNDLE_HOSTS_MAX, BUNDLE_HOSTS_MAX + 1)


@pytest.mark.parametrize("object_id", ["h", "missing"])
def test_bundle_members_are_404_for_anything_but_a_bundle(
    router_client: RouterClientFactory, object_id: str
) -> None:
    state_service.register_connection("spy", _AuthScopeSpyConnection())
    map_service.register_map("bob", _bundle_map("location", ["web-01"]))
    client = _client(router_client, Principal(name="bob"), owner="bob")
    try:
        resp = client.get("/api/v1/maps/world/bundle-members", params={"object_id": object_id})
    finally:
        state_service.unregister_connection("spy")

    assert resp.status_code == HTTPStatus.NOT_FOUND


@pytest.mark.parametrize("route", ["register", "saved"])
def test_a_config_signed_before_the_registered_one_is_refused(
    router_client: RouterClientFactory, site_secret_file: Path, route: str
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, ADMIN_PRINCIPAL, owner="admin")
    newer = sign_config({"name": "streamed", "version": 2}, _SECRET.hmac, owner="admin")
    older = sign_config({"name": "streamed", "version": 1}, _SECRET.hmac, owner="admin")
    client.post("/api/v1/maps/streamed/saved", json=newer)
    sub = manager.subscribe("admin\x00streamed", None)
    try:
        resp = client.post(f"/api/v1/maps/streamed/{route}", json=older)
    finally:
        manager.unsubscribe("admin\x00streamed", sub)

    assert resp.status_code == HTTPStatus.CONFLICT
    assert _saved_events(sub) == []
    cached = map_service.get_map("admin", "streamed")
    assert cached is not None and cached.version == 2


@pytest.mark.parametrize(
    ("viewer", "status_code"),
    [
        pytest.param(Principal(name="viewer", see_all=True), HTTPStatus.FORBIDDEN, id="viewer"),
        pytest.param(
            Principal(name="viewer", may_edit_foreign=True, see_all=True),
            HTTPStatus.OK,
            id="may save it",
        ),
    ],
)
def test_only_who_may_save_the_map_registers_it_with_unsaved_view_settings(
    router_client: RouterClientFactory,
    site_secret_file: Path,
    viewer: Principal,
    status_code: HTTPStatus,
) -> None:
    site_secret_file.write_bytes(_SECRET.reveal())
    client = _client(router_client, viewer, owner="admin")
    signed = sign_config(
        {"name": "streamed", "view": {"type": "radar"}}, _SECRET.hmac, owner="admin"
    )

    resp = client.post(
        "/api/v1/maps/streamed/register",
        params={"radar_filter": "hostgroup", "radar_filter_value": "web"},
        json=signed,
    )

    assert resp.status_code == status_code
