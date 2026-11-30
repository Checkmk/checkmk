#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from collections.abc import Iterator
from datetime import datetime, timedelta, UTC

import pytest

from cmk.ccc.resulttype import Error
from cmk.ccc.user import UserId
from cmk.gui.oauth.store.client_store import ClientId, ClientStore, RegistryFull
from cmk.gui.oauth.token.token_store import TokenStore
from cmk.gui.scopes import DEFAULT_SCOPE
from cmk.schema_migrations.oauth import schema_manager_oauth
from cmk.testlib.schema_manager import migrated_connection


@pytest.fixture
def store() -> Iterator[ClientStore]:
    with migrated_connection(schema_manager_oauth) as connection:
        yield ClientStore(connection)


def _seed_clients(store: ClientStore, n: int) -> None:
    store._connection.executemany(  # noqa: SLF001
        """
        INSERT INTO clients (client_id, redirect_uris, client_name, registered_at)
        VALUES (?, '["https://client.example/callback"]', NULL, 0)
        """,
        [(f"client-{i}",) for i in range(n)],
    )


def test_register_then_get_returns_it(store: ClientStore) -> None:
    result = store.register(["https://client.example/callback"], "Example")
    assert result.is_ok()

    assert store.get(result.ok.client_id) == result.ok


def test_two_registered_clients_are_both_retrievable(store: ClientStore) -> None:
    first = store.register(["https://client.example/first"], "First Client")
    second = store.register(["https://client.example/second"], "Second Client")
    assert first.is_ok()
    assert second.is_ok()

    assert store.get(first.ok.client_id) == first.ok
    assert store.get(second.ok.client_id) == second.ok
    assert first != second


def test_get_returns_none_for_an_unknown_client_id(store: ClientStore) -> None:
    assert store.get("does-not-exist") is None


def test_register_returns_registry_full_when_store_is_at_capacity(store: ClientStore) -> None:
    _seed_clients(store, 1000)

    assert store.register(["https://client.example/callback"], "Example") == Error(RegistryFull())


def test_register_does_not_add_a_row_when_store_is_at_capacity(store: ClientStore) -> None:
    _seed_clients(store, 1000)

    store.register(["https://client.example/callback"], "Example")

    count = store._connection.execute("SELECT COUNT(*) FROM clients").fetchone()[0]  # noqa: SLF001
    assert count == 1000


def test_register_succeeds_when_store_is_one_below_capacity(store: ClientStore) -> None:
    _seed_clients(store, 999)

    result = store.register(["https://client.example/callback"], "Example")
    assert result.is_ok()

    assert store.get(result.ok.client_id) == result.ok


# ClientStore.list


def test_list_returns_empty_list_when_store_is_empty(store: ClientStore) -> None:
    assert store.list() == []


def test_list_returns_all_clients_sorted_by_registered_at_ascending(store: ClientStore) -> None:
    store._connection.executemany(  # noqa: SLF001
        """
        INSERT INTO clients (client_id, redirect_uris, client_name, registered_at)
        VALUES (?, '["https://client.example/callback"]', NULL, ?)
        """,
        [("newest", 300), ("oldest", 100), ("middle", 200)],
    )

    assert [client.client_id for client in store.list()] == ["oldest", "middle", "newest"]


# ClientStore.delete


def test_delete_removes_single_client_and_returns_count(store: ClientStore) -> None:
    registered = store.register(["https://client.example/callback"], "Example")
    assert registered.is_ok()

    assert store.delete([registered.ok.client_id]) == 1
    assert store.get(registered.ok.client_id) is None


def test_delete_removes_multiple_clients_and_returns_count(store: ClientStore) -> None:
    first = store.register(["https://client.example/first"], "First Client")
    second = store.register(["https://client.example/second"], "Second Client")
    assert first.is_ok()
    assert second.is_ok()

    assert store.delete([first.ok.client_id, second.ok.client_id]) == 2
    assert store.get(first.ok.client_id) is None
    assert store.get(second.ok.client_id) is None


def test_delete_ignores_unknown_client_id_mixed_in(store: ClientStore) -> None:
    registered = store.register(["https://client.example/callback"], "Example")
    assert registered.is_ok()

    assert store.delete([registered.ok.client_id, "does-not-exist"]) == 1
    assert store.get(registered.ok.client_id) is None


def test_delete_with_empty_collection_is_a_noop(store: ClientStore) -> None:
    registered = store.register(["https://client.example/callback"], "Example")
    assert registered.is_ok()

    assert store.delete([]) == 0
    assert store.get(registered.ok.client_id) == registered.ok


def test_delete_dedupes_duplicate_ids_in_input(store: ClientStore) -> None:
    registered = store.register(["https://client.example/callback"], "Example")
    assert registered.is_ok()

    assert store.delete([registered.ok.client_id, registered.ok.client_id]) == 1


def test_delete_on_empty_store_returns_zero(store: ClientStore) -> None:
    assert store.delete(["does-not-exist"]) == 0


def test_delete_revokes_the_deleted_clients_tokens(store: ClientStore) -> None:
    registered = store.register(["https://client.example/callback"], "Example")
    assert registered.is_ok()
    token_store = TokenStore(store._connection)  # noqa: SLF001
    token = token_store.issue_delegated_token(
        UserId("cmkadmin"),
        serial=0,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        resource=None,
        scope=DEFAULT_SCOPE,
        client_id=registered.ok.client_id,
    )
    assert token.is_ok()
    now = datetime.now(UTC)
    grant = token_store.start_grant(
        UserId("cmkadmin"),
        serial=0,
        resource=None,
        scope=DEFAULT_SCOPE,
        client_id=registered.ok.client_id,
        expires_at=now + timedelta(days=1),
        refresh_token_expires_at=now + timedelta(hours=1),
        access_token_expires_at=now + timedelta(minutes=5),
    )
    assert grant.is_ok()

    store.delete([registered.ok.client_id])

    assert token_store.get_by_token(token.ok.access) is None
    assert token_store.get_refresh_token(grant.ok.refresh) is None


def test_ensure_builtin_creates_the_client_under_its_fixed_id(store: ClientStore) -> None:
    store.ensure_builtin(ClientId("checkmk-builtin"), "Checkmk built-in")

    client = store.get("checkmk-builtin")
    assert client is not None
    assert (client.client_name, client.redirect_uris) == ("Checkmk built-in", [])


def test_ensure_builtin_leaves_an_existing_client_unchanged(store: ClientStore) -> None:
    """Two first uses racing each other must end with the first row and no error."""
    store.ensure_builtin(ClientId("checkmk-builtin"), "Checkmk built-in")
    first = store.get("checkmk-builtin")

    store.ensure_builtin(ClientId("checkmk-builtin"), "Another name")

    assert store.list() == [first]


def test_ensure_builtin_is_not_bound_by_the_registration_limit(store: ClientStore) -> None:
    _seed_clients(store, 1000)

    store.ensure_builtin(ClientId("checkmk-builtin"), "Checkmk built-in")

    assert store.get("checkmk-builtin") is not None
