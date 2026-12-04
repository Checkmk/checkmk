#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
import json
import logging
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

import pytest

from tests.system.multisite.messaging.utils import (
    assert_message_exchange_not_working,
    assert_message_exchange_working,
    broker_pong,
    broker_stopped,
    check_broker_ping,
    p2p_connection,
    rabbitmq_info_on_failure,
    timeout,
)
from tests.testlib.system.message_broker import await_broker_ready, Timeout
from tests.testlib.system.site import Site
from tests.testlib.system.tls import CMKTLSError, tls_connect

logger = logging.getLogger(__name__)


def pong_received_message(stdout: IO[str], wait_for: int) -> bool:
    """Wait for the cmk-broker-test pong to receive a message"""
    try:
        with timeout(
            wait_for, Timeout(f"`cmk-broker-test` did not receive anything within {wait_for}s")
        ):
            for line in stdout:
                if "Received message" in line:
                    return True
    except Timeout:
        pass
    return False


@pytest.mark.usefixtures("message_broker_running")
@pytest.mark.skip_if_edition("cloud")
class TestCMKBrokerTest:
    """Make sure our cmk-broker-test tool works"""

    @pytest.mark.medium_test_chain
    def test_ping_ok(self, central_site: Site) -> None:
        """Test if we can ping ourselves"""
        with rabbitmq_info_on_failure([central_site]):
            check_broker_ping(central_site, central_site.id)

    @pytest.mark.medium_test_chain
    def test_ping_fail(self, central_site: Site) -> None:
        """Test if we can't ping a non-existing site"""
        with rabbitmq_info_on_failure([central_site]), pytest.raises(Timeout):
            check_broker_ping(central_site, "this-goes-nowhere")

    def test_pong(self, central_site: Site) -> None:
        """Test if we can pong"""
        with rabbitmq_info_on_failure([central_site]), broker_pong(central_site) as pong:
            assert pong.poll() is None  # it's running

    def test_pong_received_message(self, central_site: Site, remote_site: Site) -> None:
        """Test if the `pong_received_message` works as intended"""
        with (
            rabbitmq_info_on_failure([central_site, remote_site]),
            broker_pong(central_site) as pong,
        ):
            assert pong.stdout  # for mypy
            # nothing received so far
            assert not pong_received_message(pong.stdout, wait_for=1)
            # we can't ping locally, that will bypass the pong
            check_broker_ping(remote_site, central_site.id)
            # if the _check_broker_ping worked, the pong *must* have received a message
            assert pong_received_message(pong.stdout, wait_for=1)


def _next_free_port(site: Site, key: str, port: str) -> int:  # astrein: disable=unused-private-name
    return int(site.run(["lib/omd/next_free_port", key, port]).stdout.strip())


@pytest.mark.usefixtures("message_broker_running")
@pytest.mark.skip_if_edition("cloud")
class TestMessageBroker:
    @pytest.mark.medium_test_chain
    def test_message_broker_central_remote(self, central_site: Site, remote_site: Site) -> None:
        """Test if the connection between central and remote site works"""
        with rabbitmq_info_on_failure([central_site, remote_site]):
            assert_message_exchange_working(central_site, remote_site)

    def test_message_broker_remote_remote_via_central(
        self,
        central_site: Site,
        remote_site: Site,
        remote_site_2: Site,
    ) -> None:
        with (
            rabbitmq_info_on_failure([central_site, remote_site, remote_site_2]),
            broker_pong(remote_site),
        ):
            # test complement: should not work without the central site running:
            with broker_stopped(central_site), pytest.raises(Timeout):
                check_broker_ping(remote_site_2, remote_site.id)

            check_broker_ping(remote_site_2, remote_site.id)

    def test_message_broker_remote_remote_p2p(
        self, central_site: Site, remote_site: Site, remote_site_2: Site
    ) -> None:
        with (
            rabbitmq_info_on_failure([central_site, remote_site, remote_site_2]),
            p2p_connection(central_site, remote_site, remote_site_2),
            broker_pong(remote_site),
            broker_stopped(central_site),
        ):
            check_broker_ping(remote_site_2, remote_site.id)

    def test_p2p_bidirectional(
        self, central_site: Site, remote_site: Site, remote_site_2: Site
    ) -> None:
        """Verify that a p2p connection enables message exchange in both directions."""
        with (
            rabbitmq_info_on_failure([central_site, remote_site, remote_site_2]),
            p2p_connection(central_site, remote_site, remote_site_2),
            broker_stopped(central_site),
        ):
            # remote_site_2 → remote_site
            assert_message_exchange_working(remote_site, remote_site_2)
            # remote_site → remote_site_2
            assert_message_exchange_working(remote_site_2, remote_site)

    def test_p2p_fallback_to_central_routing_after_removal(
        self, central_site: Site, remote_site: Site, remote_site_2: Site
    ) -> None:
        """After a p2p connection is removed,
        message routing between remote sites should revert to requiring the central site."""
        with rabbitmq_info_on_failure([central_site, remote_site, remote_site_2]):
            with (
                p2p_connection(central_site, remote_site, remote_site_2),
                broker_stopped(central_site),
            ):
                assert_message_exchange_working(remote_site, remote_site_2)
                assert_message_exchange_working(remote_site_2, remote_site)
            # p2p removed; verify stale shovels/bindings are not keeping direct routing alive
            with broker_stopped(central_site):
                assert_message_exchange_not_working(remote_site, remote_site_2)
            # central routing must be restored
            assert_message_exchange_working(remote_site, remote_site_2)
            assert_message_exchange_working(remote_site_2, remote_site)

    def test_p2p_message_exchange_after_remote_broker_restart(
        self, central_site: Site, remote_site: Site, remote_site_2: Site
    ) -> None:
        """After one remote's broker is restarted,
        the p2p shovel recovers and message exchange resumes without manual intervention."""
        with (
            rabbitmq_info_on_failure([central_site, remote_site, remote_site_2]),
            p2p_connection(central_site, remote_site, remote_site_2),
        ):
            with broker_stopped(remote_site):
                pass
            # broker_stopped already awaits remote_site; also wait for shovels on the other
            # side (remote_site_2) to reconnect before removing central from the path
            await_broker_ready(central_site, remote_site, remote_site_2)
            with broker_stopped(central_site):
                assert_message_exchange_working(remote_site, remote_site_2)
                assert_message_exchange_working(remote_site_2, remote_site)

    def test_rabbitmq_port_change(self, central_site: Site, remote_site: Site) -> None:
        """Ensure that sites can still communicate after the message broker port is changed"""
        with rabbitmq_info_on_failure([central_site, remote_site]):
            site_connection = central_site.openapi.sites.show(remote_site.id)
            site_connection_port = int(
                site_connection["configuration_connection"]["message_broker_port"]
            )
            assert site_connection_port == remote_site.message_broker_port

            remote_site.set_config(
                "RABBITMQ_PORT", str(site_connection_port + 1), with_restart=True
            )
            await_broker_ready(central_site, remote_site)
            site_connection["configuration_connection"]["message_broker_port"] = (
                remote_site.get_config("RABBITMQ_PORT")
            )
            central_site.openapi.sites.update(remote_site.id, site_connection)

            # ensure changes are not in effect before activated
            assert_message_exchange_not_working(central_site, remote_site)

            central_site.openapi.changes.activate_and_wait_for_completion()
            assert_message_exchange_working(central_site, remote_site)


@contextmanager
def _setup_host(site: Site, hostname: str) -> Iterator[None]:
    host_attributes = {
        "site": site.id,
        "ipaddress": "127.0.0.1",
        "tag_agent": "cmk-agent",
    }
    try:
        site.openapi.hosts.create(hostname=hostname, attributes=host_attributes, bake_agent=False)
        yield
    finally:
        site.openapi.hosts.delete(hostname)
        site.openapi.changes.activate_and_wait_for_completion()


@pytest.mark.usefixtures("message_broker_running")
class TestMessageBrokerChangeActivation:
    @pytest.mark.skip_if_edition("cloud")
    def test_message_broker_activation(self, central_site: Site, remote_site: Site) -> None:
        """Test if a change on a single site still correctly keeps the definitions in RabbitMQ consistent and the broker working"""
        with rabbitmq_info_on_failure([central_site, remote_site]):
            assert_message_exchange_working(central_site, remote_site)
            # dummy change to trigger activation for the central site, but not the remote
            with _setup_host(central_site, "message-broker-dummy-host"):
                central_site.openapi.changes.activate_and_wait_for_completion(
                    sites=[central_site.id]
                )

                rabbitmq_bindings = json.loads(
                    central_site.check_output(
                        ["rabbitmqctl", "list_bindings", "--formatter", "json"]
                    )
                )
                remote_site_bindings = [
                    binding
                    for binding in rabbitmq_bindings
                    if binding["destination_name"] == f"cmk.intersite.{remote_site.id}"
                ]
                assert remote_site_bindings, (
                    "No bindings found for remote site after central site change activation"
                )
                assert_message_exchange_working(central_site, remote_site)


def _broker_users(site: Site) -> set[str]:
    return {
        user["user"]
        for user in json.loads(
            site.check_output(["rabbitmqctl", "list_users", "--formatter", "json"])
        )
    }


@pytest.mark.usefixtures("message_broker_running")
@pytest.mark.skip_if_edition("cloud")
class TestRemoteLocalActivationBrokerSafety:
    def test_local_activation_on_remote_keeps_central_broker_user(
        self, central_site: Site, remote_site: Site
    ) -> None:
        """A local activation on a remote site must not delete the central broker user.

        Cron-driven local activations (e.g. agent auto-registration) run the activation
        on remote sites too; the broker definitions must not be recomputed there from the
        remote's local-only site list, which would delete the central site's user and
        break EXTERNAL authentication (SUP-29435). We reproduce that local
        broker-activation step in isolation on the remote and verify the connection
        survives.
        """
        with rabbitmq_info_on_failure([central_site, remote_site]):
            assert central_site.id in _broker_users(remote_site)
            assert_message_exchange_working(central_site, remote_site)

            remote_site.python_helper("helper_local_broker_activation.py").check_output()

            assert central_site.id in _broker_users(remote_site), (
                "Local activation on the remote deleted the central site's broker user"
            )
            assert_message_exchange_working(central_site, remote_site)


@pytest.fixture(scope="session", name="broker_ca")
def site_ca_fixture(central_site: Site, tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("ca") / "broker.pem"
    path.write_bytes(central_site.read_file("etc/rabbitmq/ssl/ca_cert.pem", encoding=None))
    return path


UNSUPPORTED_VERSIONS = (
    ssl.TLSVersion.SSLv3,
    ssl.TLSVersion.TLSv1,
    ssl.TLSVersion.TLSv1_1,
    ssl.TLSVersion.TLSv1_2,
)
SUPPORTED_VERSIONS = (ssl.TLSVersion.TLSv1_3,)


@pytest.mark.usefixtures("message_broker_running")
@pytest.mark.parametrize("tls_version", UNSUPPORTED_VERSIONS, ids=lambda v: v.name)
def test_unsupported_tls_versions(
    central_site: Site, broker_ca: Path, tls_version: ssl.TLSVersion
) -> None:
    with pytest.raises(CMKTLSError):
        tls_connect(
            central_site.http_address,
            central_site.message_broker_port,
            broker_ca,
            tls_version,
            might_expect_client_cert=True,
        )


@pytest.mark.usefixtures("message_broker_running")
@pytest.mark.medium_test_chain
@pytest.mark.parametrize("tls_version", SUPPORTED_VERSIONS, ids=lambda v: v.name)
def test_supported_tls_versions(
    central_site: Site, broker_ca: Path, tls_version: ssl.TLSVersion
) -> None:
    tls_connect(
        central_site.http_address,
        central_site.message_broker_port,
        broker_ca,
        tls_version,
        might_expect_client_cert=True,
    )
