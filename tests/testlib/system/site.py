#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

"""Module for managing Checkmk test sites.

This module provides classes and functions for managing Checkmk test sites. The main classes are
    - Site:
        encapsulates operations for managing a Checkmk site within a test environment.
    - SiteFactory`:
        provides a factory for creating and managing (including teardown of) Checkmk
        test sites.
    - PythonHelper:
        provides a helper for running Python scripts within a Checkmk test site.
"""

import ast
import glob
import inspect
import json
import logging
import os
import pprint
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from http import HTTPStatus
from pathlib import Path
from pprint import pformat
from typing import Any, ClassVar, Final, Literal, overload

import pytest
import pytest_check
import requests
from pydantic import BaseModel

from cmk import trace
from cmk.crypto.certificate import Certificate
from cmk.crypto.password import Password
from cmk.crypto.secrets import Secret
from cmk.licensing.basics.paths import get_licensing_dir
from cmk.livestatus_client import MKLivestatusException, SingleSiteConnection
from tests.testlib.common.repo import current_branch_name, repo_path
from tests.testlib.common.utils import wait_until
from tests.testlib.common.utils2 import (
    check_output,
    copy,
    execute,
    get_processes_by_cmdline,
    is_cleanup_enabled,
    is_containerized,
    makedirs,
    PExpectDialog,
    read_file,
    restart_httpd,
    run,
    ServiceInfo,
    spawn_expect_process,
    write_file,
)
from tests.testlib.common.version import (
    CMKPackageInfo,
    CMKVersion,
    edition_from_env,
    get_min_version,
    TypeCMKEdition,
    version_from_env,
)
from tests.testlib.system.openapi_session import (
    AgentReceiverApiSession,
    CMKOpenApiSession,
    UnexpectedResponse,
)
from tests.testlib.system.pytest_helpers.options import (
    ARG_REUSE,
    ARG_SITE_ID,
    ENV_VAR_CLEANUP,
    ENV_VAR_EDITION,
    ENV_VAR_REUSE,
    ENV_VAR_SITE_ID,
    ENV_VAR_VERSION,
)
from tests.testlib.system.web_session import CMKWebSession

logger = logging.getLogger(__name__)
tracer = trace.get_tracer()

ADMIN_USER: Final[str] = "cmkadmin"
AUTOMATION_USER: Final[str] = "not_automation"
PYTHON_VERSION_MAJOR, PYTHON_VERSION_MINOR = sys.version_info.major, sys.version_info.minor


@dataclass
class TracingConfig:
    collect_traces: bool
    otlp_endpoint: str
    extra_resource_attributes: Mapping[str, str]


class CMKCoreType(StrEnum):
    CMC = "cmc"
    NAGIOS = "nagios"


NO_TRACING = TracingConfig(collect_traces=False, otlp_endpoint="", extra_resource_attributes={})

_LIVESTATUS_OBJECT_TIMEOUT = 60

# The JSON of the REST API inventory endpoint. The whole host tree is validated, so the values
# must cover everything the inventory serialiser can emit, not only what a test reads.
_InventoryValue = int | float | str | bool | None


class InventoryAttributes(BaseModel):
    pairs: Mapping[str, _InventoryValue]


class InventoryTable(BaseModel):
    key_columns: Sequence[str]
    rows: Sequence[Mapping[str, _InventoryValue]]


class InventoryNode(BaseModel):
    attributes: InventoryAttributes
    table: InventoryTable
    nodes: Mapping[str, InventoryNode]


class Site:
    """
    Represents a Checkmk site for test and development environments.

    This class encapsulates the operations and configurations necessary to manage a Checkmk site,
    including installation, lifecycle management, command execution, and file operations.
    It provides high-level methods to restart core services, schedule checks, query the site status,
    and manipulate site-related files and configurations.
    """

    def __init__(
        self,
        package: CMKPackageInfo,
        site_id: str,
        reuse: bool = True,
        admin_password: str = "cmk",
        enforce_english_gui: bool = True,
        check_wait_timeout: int = 20,
    ) -> None:
        if not site_id:
            raise RuntimeError("A site needs a non-empty id")
        self.id = site_id
        self.root = Path("/omd/sites") / self.id
        self._package = package
        # keep track of the initial installation status to be able to
        # uninstall only if the version was not installed already
        self._package_was_preinstalled = self._package.is_installed()

        self.reuse = reuse

        self.http_proto = "http"
        self.http_address = "127.0.0.1"
        self._apache_port: int | None = None  # internal cache for the port
        self._message_broker_port: int | None = None

        self._livestatus_port: int | None = None
        self.admin_password = admin_password
        self._automation_secret: Password | None = None

        self.enforce_english_gui = enforce_english_gui

        self.check_wait_timeout = check_wait_timeout

        # Set once the site failed to reach a running state, so that the wait for it is not
        # paid again by every later ensure_running() call.
        self._failed_to_settle = False

        # We start with ADMIN_USER and change it to the automation user once it is created
        self.openapi = CMKOpenApiSession(
            host=self.http_address,
            port=self.apache_port if self.exists() else 80,
            user=ADMIN_USER,
            password=self.admin_password,
            site=self.id,
            site_version=self._package.version,
            site_edition=self._package.edition,
        )
        self.openapi_agent_receiver = AgentReceiverApiSession(
            openapi_session=self.openapi,
        )

        self.result_dir.mkdir(parents=True, exist_ok=True)
        self.known_crashes: set[Path] = set()

    @property
    def alias(self) -> str:
        return self.id.replace("_", " ").capitalize()

    @property
    def version(self) -> CMKVersion:
        return self._package.version

    @property
    def edition(self) -> TypeCMKEdition:
        return self._package.edition

    @property
    def package(self) -> CMKPackageInfo:
        return self._package

    @package.setter
    def package(self, package: CMKPackageInfo) -> None:
        self._package = package
        self._package_was_preinstalled = self._package.is_installed()

    @property
    def apache_port(self) -> int:
        if self._apache_port is None:
            self._apache_port = int(self.get_config("APACHE_TCP_PORT", "5000"))
        return self._apache_port

    @property
    def url_prefix(self) -> str:
        """This gives the prefix for the URL of the site."""
        return f"{self.http_proto}://{self.http_address}:{self.apache_port}/{self.id}/"

    @property
    def internal_url(self) -> str:
        """This gives the address-port combination where the site-Apache process listens."""
        return self.url_prefix + "check_mk/"

    @property
    def internal_url_mobile(self) -> str:
        return self.internal_url + "mobile.py"

    @property
    def licensing_dir(self) -> Path:
        return get_licensing_dir(self.root)

    # Previous versions of integration/composition tests needed this distinction. This is no
    # longer the case and can be safely removed once all tests switch to either one of url
    # or internal_url.
    url = internal_url

    @property
    def livestatus_port(self) -> int:
        if self._livestatus_port is None:
            raise Exception("Livestatus TCP not opened yet")
        return self._livestatus_port

    @property
    def live(self) -> SingleSiteConnection:
        # Note: If the site comes from a SiteFactory instance, the TCP connection
        # is insecure, i.e. no TLS.
        live = SingleSiteConnection("tcp:%s:%d" % (self.http_address, self.livestatus_port))
        live.set_timeout(2)
        return live

    @property
    def message_broker_port(self) -> int:
        if self._message_broker_port is None:
            self._message_broker_port = int(self.get_config("RABBITMQ_PORT", "5672"))
        return self._message_broker_port

    def url_for_path(self, path: str) -> str:
        """
        Computes a full URL inkl. http://... from a URL starting with the path.
        In case no path component is in URL, prepend "/[site]/check_mk" to the path.
        """
        if path.startswith("http") or "://" in path:
            raise RuntimeError(f"Expected a path, not a URL: {path!r}")

        if "/" not in urllib.parse.urlparse(path).path:
            path = f"/{self.id}/check_mk/{path}"
        return f"{self.http_proto}://{self.http_address}:{self.apache_port}{path}"

    def wait_for_core_reloaded(self, after: float) -> None:
        # Activating changes can involve an asynchronous(!) monitoring
        # core restart/reload, so e.g. querying a Livestatus table immediately
        # might not reflect the changes yet. Ask the core for a successful reload.
        def config_reloaded() -> bool:
            try:
                new_t: int = self.live.query_value("GET status\nColumns: program_start\n")
            except MKLivestatusException:
                # Seems like the socket may vanish for a short time. Keep waiting in case
                # of livestatus (connection) issues...
                return False
            return new_t > after

        wait_until(
            config_reloaded,
            timeout=120,
            interval=0.2,
            condition_name=f"core of site {self.id} reloaded",
        )

    @tracer.instrument("Site.restart_core")
    def restart_core(self) -> None:
        # Remember the time for the core reload check and wait a second because the program_start
        # is reported as integer and wait_for_core_reloaded() compares with ">".
        before_restart = time.time()
        time.sleep(1)
        self.omd("restart", "core")
        self.wait_for_core_reloaded(before_restart)

    def wait_for_host_in_livestatus(
        self, hostname: str, timeout: float = _LIVESTATUS_OBJECT_TIMEOUT
    ) -> None:
        """Wait until the monitoring core knows the host."""
        self._wait_for_object_in_livestatus(
            f"GET hosts\nColumns: name\nFilter: name = {hostname}\n",
            f"host '{hostname}' is monitored",
            timeout,
        )

    def wait_for_service_in_livestatus(
        self, hostname: str, service_description: str, timeout: float = _LIVESTATUS_OBJECT_TIMEOUT
    ) -> None:
        """Wait until the monitoring core knows the service."""
        self._wait_for_object_in_livestatus(
            "GET services\nColumns: description\n"
            f"Filter: host_name = {hostname}\n"
            f"Filter: description = {service_description}\n",
            f"service '{service_description}' of host '{hostname}' is monitored",
            timeout,
        )

    def _wait_for_object_in_livestatus(
        self, query: str, condition_name: str, timeout: float
    ) -> None:
        """Wait until a livestatus query matches an object.

        Activating changes returns before the core has finished re-reading its
        configuration, so an object can be missing from livestatus for a moment after
        the activation completed. Livestatus cannot be asked to wait for this itself:
        its `WaitObject` header rejects a primary key the core does not know yet.
        """

        def _is_monitored() -> bool:
            try:
                return bool(self.live.query(query))
            except MKLivestatusException:
                # The socket vanishes for a moment while the core re-reads its config.
                return False

        wait_until(_is_monitored, timeout=timeout, interval=1, condition_name=condition_name)

    @tracer.instrument("Site.send_host_check_result")
    def send_host_check_result(
        self,
        hostname: str,
        state: int,
        output: str,
        expected_state: int | None = None,
        wait_timeout: int | None = None,
    ) -> None:
        if expected_state is None:
            expected_state = state
        self.wait_for_host_in_livestatus(hostname)
        last_check_before = self._last_host_check(hostname)
        command_timestamp = self._command_timestamp(last_check_before)
        self.live.command(
            f"[{command_timestamp:.0f}] PROCESS_HOST_CHECK_RESULT;{hostname};{state};{output}"
        )
        self._wait_for_next_host_check(
            hostname,
            last_check_before,
            command_timestamp,
            expected_state,
            wait_timeout,
        )

    @tracer.instrument("Site.send_service_check_result")
    def send_service_check_result(
        self,
        hostname: str,
        service_description: str,
        state: int,
        output: str,
        expected_state: int | None = None,
        wait_timeout: int | None = None,
    ) -> None:
        if expected_state is None:
            expected_state = state
        self.wait_for_service_in_livestatus(hostname, service_description)
        last_check_before = self._last_service_check(hostname, service_description)
        command_timestamp = self._command_timestamp(last_check_before)
        self.live.command(
            f"[{command_timestamp:.0f}] PROCESS_SERVICE_CHECK_RESULT;{hostname};"
            f"{service_description};{state};{output}"
        )
        self._wait_for_next_service_check(
            hostname,
            service_description,
            last_check_before,
            command_timestamp,
            expected_state,
            wait_timeout,
        )

    @tracer.instrument("Site.schedule_check")
    def schedule_check(
        self,
        hostname: str,
        service_description: str,
        expected_state: int | None = None,
        wait_timeout: int | None = None,
    ) -> None:
        logger.debug(
            "%(hostname)s;%(service_description)s schedule check",
            {"hostname": hostname, "service_description": service_description},
        )
        self.wait_for_service_in_livestatus(hostname, service_description)
        last_check_before = self._last_service_check(hostname, service_description)
        logger.debug(
            "%(hostname)s;%(service_description)s last check before %(last_check_before)r",
            {
                "hostname": hostname,
                "service_description": service_description,
                "last_check_before": last_check_before,
            },
        )

        command_timestamp = self._command_timestamp(last_check_before)

        command = (
            f"[{command_timestamp:.0f}] SCHEDULE_FORCED_SVC_CHECK;{hostname};"
            f"{service_description};{command_timestamp:.0f}"
        )

        logger.debug(
            "%(hostname)s;%(service_description)s: %(command)r",
            {
                "hostname": hostname,
                "service_description": service_description,
                "command": command,
            },
        )

        self.live.command(command)

        self._wait_for_next_service_check(
            hostname,
            service_description,
            last_check_before,
            command_timestamp,
            expected_state,
            wait_timeout,
        )

    @tracer.instrument("Site.reschedule_services")
    def reschedule_services(
        self,
        hostname: str,
        max_count: int = 10,
        strict: bool = True,
        wait_timeout: int | None = None,
    ) -> None:
        """Reschedule services in the test-site for a given host until no pending services are
        found.

        Args:
            hostname: Name of the target host.
            max_count: Maximum number of iterations.
            strict: Assert having no pending services.
            wait_timeout: Number of seconds to wait for the service check.
        """
        count = 0
        while (
            len(pending_services := self.get_host_services(hostname, pending=True)) > 0
            and count < max_count
        ):
            logger.info(
                "The following services in %(hostname)s host are in pending state:\n"
                "%(pending_services)s\n"
                "Rescheduling checks...",
                {"hostname": hostname, "pending_services": pformat(pending_services)},
            )
            self.schedule_check(hostname, "Check_MK", 0, wait_timeout)
            count += 1

        if strict and pending_services:
            raise AssertionError(
                "The following services are in pending state after rescheduling checks:"
                f"\n{pformat(pending_services)}\n"
            )
        if pending_services:
            logger.info(
                '%(pending_count)s pending service(s) found on host "%(hostname)s": %(services)s',
                {
                    "pending_count": len(pending_services),
                    "hostname": hostname,
                    "services": ",".join(list(pending_services.keys())),
                },
            )

    def is_service_in_expected_state_after_rescheduling(
        self, host_name: str, service_name: str, expected_state: int
    ) -> bool:
        """Reschedule the 'Check_MK' and check if the service reaches the expected state."""
        self.schedule_check(host_name, "Check_MK", 0, 5)
        actual_service_state: int = self.live.query_value(
            f"GET services\nColumns: state\nFilter: host_name = {host_name}\n"
            f"Filter: service_description = {service_name}\n"
        )
        return actual_service_state == expected_state

    @tracer.instrument("Site.wait_for_service_state_update")
    def wait_for_services_state_update(
        self,
        hostname: str,
        service_description: str,
        expected_state: int,
        wait_timeout: int,
        max_count: int = 10,
    ) -> None:
        """Wait for the update of the provided service util no pending services are found"""
        self.wait_for_service_in_livestatus(hostname, service_description)
        count = 0
        while (
            len(pending_services := self.get_host_services(hostname, pending=True)) > 0
            and count < max_count
        ):
            logger.info(
                "The following services in %(hostname)s host are in pending state:\n"
                "%(pending_services)s\n"
                "Waiting for the next update...",
                {"hostname": hostname, "pending_services": pformat(pending_services)},
            )
            last_check_before = self._last_service_check(hostname, service_description)
            logger.debug(
                "%(hostname)s;%(service_description)s last check before %(last_check_before)r",
                {
                    "hostname": hostname,
                    "service_description": service_description,
                    "last_check_before": last_check_before,
                },
            )

            command_timestamp = self._command_timestamp(last_check_before)
            self._wait_for_next_service_check(
                hostname,
                service_description,
                last_check_before,
                command_timestamp,
                expected_state,
                wait_timeout,
            )
            count += 1

        if pending_services:
            raise AssertionError(
                "The following services are in pending state after waiting:"
                f"\n{pformat(pending_services)}\n"
            )

    def get_host_services(
        self,
        hostname: str,
        pending: bool | None = None,
        extra_columns: Sequence[str] = (),
    ) -> dict[str, ServiceInfo]:
        """Return dict for all services in the given site and host.

        If pending=True, return the pending services only.
        """
        services = {}

        mandatory_columns = ["state", "plugin_output"]

        columns = mandatory_columns + [
            column for column in extra_columns if column not in mandatory_columns
        ]

        for service in self.openapi.services.get_host_services(
            hostname, columns=columns, pending=pending
        ):
            services[service["extensions"]["description"]] = ServiceInfo(
                state=service["extensions"]["state"],
                summary=service["extensions"]["plugin_output"],
                extra_columns={
                    column: service["extensions"][column]
                    for column in extra_columns
                    if column in service["extensions"]
                },
            )
        return services

    def set_timezone(self, timezone: str) -> None:
        """Set the timezone of the site."""
        if not timezone:
            return
        restart_site = self.is_running()
        self.stop()
        environment = [
            _
            for _ in self.read_file("etc/environment").splitlines()
            if not _.strip().startswith("TZ=")
        ] + [f"TZ={timezone}"]
        self.write_file("etc/environment", "\n".join(environment) + "\n")
        if restart_site:
            self.start()

    @staticmethod
    def _command_timestamp(last_check_before: float) -> float:
        # Ensure the next check result is not in same second as the previous check
        timestamp = time.time()
        while int(last_check_before) == int(timestamp):
            timestamp = time.time()
            time.sleep(0.1)
        return timestamp

    def _wait_for_next_host_check(
        self,
        hostname: str,
        last_check_before: float,
        command_timestamp: float,
        expected_state: int | None = None,
        wait_timeout: int | None = None,
    ) -> None:
        query: str = (
            "GET hosts\n"
            "Columns: last_check state plugin_output\n"
            f"Filter: host_name = {hostname}\n"
            f"WaitObject: {hostname}\n"
            f"WaitTimeout: {(wait_timeout or self.check_wait_timeout) * 1000:d}\n"
            f"WaitTrigger: check\n"
            f"WaitCondition: last_check > {last_check_before:.0f}\n"
        )
        if expected_state is not None:
            query += f"WaitCondition: state = {expected_state}\n"
        last_check, state, plugin_output = self.live.query_row(query)
        self._verify_next_check_output(
            command_timestamp,
            last_check,
            last_check_before,
            state,
            expected_state,
            plugin_output,
            wait_timeout,
        )

    def _wait_for_next_service_check(
        self,
        hostname: str,
        service_description: str,
        last_check_before: float,
        command_timestamp: float,
        expected_state: int | None = None,
        wait_timeout: int | None = None,
    ) -> None:
        query: str = (
            "GET services\n"
            "Columns: last_check state plugin_output\n"
            f"Filter: host_name = {hostname}\n"
            f"Filter: description = {service_description}\n"
            f"WaitObject: {hostname};{service_description}\n"
            f"WaitTimeout: {(wait_timeout or self.check_wait_timeout) * 1000:d}\n"
            f"WaitCondition: last_check > {last_check_before:.0f}\n"
            "WaitCondition: has_been_checked = 1\n"
            "WaitTrigger: check\n"
        )
        if expected_state is not None:
            query += f"WaitCondition: state = {expected_state}\n"
        last_check, state, plugin_output = self.live.query_row(query)
        self._verify_next_check_output(
            command_timestamp,
            last_check,
            last_check_before,
            state,
            expected_state,
            plugin_output,
            wait_timeout,
        )

    def _verify_next_check_output(
        self,
        command_timestamp: float,
        last_check: float,
        last_check_before: float,
        state: int,
        expected_state: int | None,
        plugin_output: str,
        wait_timeout: int | None = None,
    ) -> None:
        logger.debug(
            "processing check result took %(duration)0.2f seconds",
            {"duration": time.time() - command_timestamp},
        )
        if not last_check > last_check_before:
            timeout_ = wait_timeout or self.check_wait_timeout
            exc_msg = [
                f"Check result not processed within {timeout_} seconds.",
                f"Scheduled at: {datetime.fromtimestamp(command_timestamp)}",
            ]
            if last_check == 0:
                exc_msg.append("Service discovery has not started yet!")
            else:
                last_check_before_ = (
                    last_check_before
                    if last_check_before == 0
                    else datetime.fromtimestamp(last_check_before)
                )
                exc_msg.extend(
                    [
                        f"Latest check: {datetime.fromtimestamp(last_check)}",
                        f"Previous check: {last_check_before_}",
                    ]
                )
            raise TimeoutError("\n".join(exc_msg))
        if expected_state is None:
            return
        if state != expected_state:
            raise AssertionError(
                f"Expected {expected_state} state, got {state} state, output {plugin_output}"
            )

    def _last_host_check(self, hostname: str) -> float:
        last_check: int = self.live.query_value(
            f"GET hosts\nColumns: last_check\nFilter: host_name = {hostname}\n"
        )
        return last_check

    def _last_service_check(self, hostname: str, service_description: str) -> float:
        last_check: int = self.live.query_value(
            "GET services\n"
            "Columns: last_check\n"
            f"Filter: host_name = {hostname}\n"
            f"Filter: service_description = {service_description}\n"
        )
        return last_check

    def wait_until_service_has_been_checked(
        self, hostname: str, service_name: str, timeout: int = 10
    ) -> None:
        """Wait until the given service has been executed for a given host.

        Args:
            hostname: The hostname to check.
            service_name: The name of the service to check.
            timeout: The maximum time to wait for the service to be executed (in seconds).

        Raises:
            TimeoutError: If the service has not been executed within the timeout.
        """

        def _has_ping_been_executed() -> bool:
            """Check if the PING service has been executed."""
            host_services = self.get_host_services(hostname, extra_columns=("has_been_checked",))
            return bool(host_services[service_name].extra_columns["has_been_checked"] == 1)

        wait_until(_has_ping_been_executed, timeout=timeout, interval=0.5)

    def get_host_state(self, hostname: str) -> int:
        state: int = self.live.query_value(
            f"GET hosts\nColumns: state\nFilter: host_name = {hostname}"
        )
        return state

    def get_inventory_tree(self, host_name: str) -> InventoryNode:
        trees = self.openapi.inventory.get_trees([host_name])
        if host_name not in trees:
            raise AssertionError(f"{host_name!r} has no HW/SW inventory tree.")
        return InventoryNode.model_validate(trees[host_name])

    @staticmethod
    def _inventory_node(tree: InventoryNode, path: Sequence[str]) -> InventoryNode:
        node = tree
        for node_name in path:
            try:
                node = node.nodes[node_name]
            except KeyError as exc:
                exc.add_note(f"The inventory tree has no {' > '.join(path)!r} node.")
                raise exc
        return node

    @staticmethod
    def get_inventory_attributes(tree: InventoryNode, path: Sequence[str]) -> Mapping[str, str]:
        pairs = Site._inventory_node(tree, path).attributes.pairs
        return {key: str(value) for key, value in pairs.items()}

    @staticmethod
    def get_inventory_rows(tree: InventoryNode, path: Sequence[str]) -> Sequence[Mapping[str, str]]:
        rows = Site._inventory_node(tree, path).table.rows
        return [{key: str(value) for key, value in row.items()} for row in rows]

    def execute(
        self,
        cmd: list[str],
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> subprocess.Popen[str]:
        return execute(cmd, preserve_env=preserve_env, sudo=True, substitute_user=self.id, **kwargs)

    @overload
    def run(
        self,
        args: list[str],
        encoding: str = "utf-8",
        capture_output: bool = True,
        check: bool = True,
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str]: ...

    @overload
    def run(
        self,
        args: list[str],
        encoding: None,
        capture_output: bool = True,
        check: bool = True,
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[bytes]: ...

    def run(
        self,
        args: list[str],
        encoding: str | None = "utf-8",
        capture_output: bool = True,
        check: bool = True,
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
        return run(
            args=args,
            capture_output=capture_output,
            check=check,
            input_=input_,
            encoding=encoding,
            preserve_env=preserve_env,
            sudo=True,
            substitute_user=self.id,
            **kwargs,
        )

    @overload
    def check_output(
        self,
        cmd: list[str],
        encoding: str = "utf-8",
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> str: ...

    @overload
    def check_output(
        self,
        cmd: list[str],
        encoding: None,
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> bytes: ...

    def check_output(
        self,
        cmd: list[str],
        encoding: str | None = "utf-8",
        input_: str | None = None,
        preserve_env: list[str] | None = None,
        **kwargs: Any,
    ) -> str | bytes:
        """Mimics subprocess.check_output while running a process as the site user.

        Returns the stdout of the process.
        """
        return check_output(
            cmd=cmd,
            input_=input_,
            encoding=encoding,
            preserve_env=preserve_env,
            sudo=True,
            substitute_user=self.id,
            **kwargs,
        )

    @contextmanager
    def copy_file(self, source_path: str | Path, target_path: str | Path) -> Iterator[Path]:
        """Temporarily copies a file from the same directory as the caller to the site.

        The copy only lives as long as the context: it is deleted from the site again when
        the `with` block exits, also on error.

        If absolute paths are passed, those will override the default source and target paths.

        Args:
            source_path: Source path of the file (either absolute or relative to the callers folder).
            target_path: Target path of the file (either absolute or relative to the site).
        """
        caller_file = Path(inspect.stack()[2].filename)
        source_path = caller_file.parent / source_path
        target_path = self.path(target_path)
        self.makedirs(target_path.parent)
        copy(source_path, target_path, owner=self.id)
        try:
            yield target_path
        finally:
            self.delete_file(target_path)

    def python_helper(self, name: str) -> PythonHelper:
        caller_file = Path(inspect.stack()[1].filename)
        helper_file = caller_file.parent / name
        return PythonHelper(self, helper_file)

    def delete_qs_config_bundle(self, bundle_id: str) -> subprocess.CompletedProcess[str]:
        """Delete a quick setup configuration bundle and all objects it owns.

        Exit 0: deleted; 1: absent (acceptable after a partial setup).
        Raises ``RuntimeError`` for any other exit code.
        """
        logger.info("Deleting quick setup bundle: %r", bundle_id)
        result = self.python_helper("_helper_delete_qs_config_bundle.py").run(
            args=[bundle_id], check=False
        )
        if result.returncode == 1:
            logger.debug("Quick setup bundle %r did not exist! No need to delete ...", bundle_id)
        elif result.returncode != 0:
            raise RuntimeError(
                f"Bundle deletion for {bundle_id!r} failed (exit {result.returncode}):\n"
                f"{result.stderr}"
            )
        return result

    def omd(self, mode: str, *args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
        """run the "omd" command with the given mode and arguments.

        Args:
            mode (str): The mode of the "omd" command. e.g. "status", "restart", "start", "stop", "reload"
            args (str): More (optional) arguments to the "omd" command.
            check (bool, optional): Run cmd as check/strict - raise Exception on rc!=0.

        raises:
            subprocess.CalledProcessError: If check is True and the return code is not 0.
                Will also contain the output of the command in the exception message.

        Returns:
            CompletedProcess: the process object resulted from the "omd" command
        """
        cmd = ["omd", mode] + list(args)
        logger.debug("Executing: %(cmd)s", {"cmd": subprocess.list2cmdline(cmd)})
        completed_process = self.run(cmd, check=check)
        logger.debug("Exit code: %(returncode)d", {"returncode": completed_process.returncode})
        if completed_process.stdout:
            logger.debug("Stdout:")
            for line in completed_process.stdout.strip().split("\n"):
                logger.debug("> %(line)s", {"line": line})
        if completed_process.stderr:
            logger.info("Stderr:")
            for line in completed_process.stderr.strip().split("\n"):
                logger.info("> %(line)s", {"line": line})

        if mode == "status":
            logger.debug(
                "OMD status: %(returncode)d (%(status)s)",
                {
                    "returncode": completed_process.returncode,
                    "status": {
                        0: "fully running",
                        1: "fully stopped",
                        2: "partially running",
                    }.get(completed_process.returncode, "unknown meaning"),
                },
            )

        return completed_process

    def _run_and_log_errors(self, cmd: list[str], description: str = "", sudo: bool = False) -> str:
        """Run a command whose failure must never fail the test, and return its output.

        Two kinds of command are run this way. Diagnostics are collected while something has
        already gone wrong, and must not mask the original problem by failing themselves.
        Artifact collection races with the site, which keeps writing and removing files while
        the results are copied, so a file vanishing mid-copy must not fail a test which
        otherwise passed.

        Commands that only touch the result directory itself, creating it, renaming within
        it, handing it to the test user, are deliberately not run this way: nothing raced with
        them, so failing there is honest trouble and has to be noticed.

        The command runs as the site user unless `sudo` is set, which the results need: they
        are written outside the site.
        """
        description = description or subprocess.list2cmdline(cmd)
        logger.info("%(description)s", {"description": description})
        try:
            if sudo:
                return check_output(cmd, sudo=True, stderr=subprocess.STDOUT)
            return self.check_output(cmd, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError as excp:
            logger.warning(
                "%(description)s failed and is skipped (exit code %(returncode)d)",
                {"description": description, "returncode": excp.returncode},
            )
            return str(excp.output or "")

    def path(self, rel_path: str | Path) -> Path:
        return self.root / rel_path

    def file_timestamp_ms(self, rel_path: str | Path) -> int:
        """Return the last modification time of a file, in milliseconds.

        Read it through python: ubuntu-26.04 ships the uutils coreutils, whose `date`
        ignores the field width of `+%s%3N` and returns nanoseconds, and whose `stat`
        ignores the precision of `%.3Y`. Callers then compared nanoseconds against
        milliseconds and waited out their timeout (CMK-35803).
        """
        try:
            stdout = self.check_output(
                [
                    "python3",
                    "-c",
                    "import os, sys; print(os.stat(sys.argv[1]).st_mtime_ns // 1000000)",
                    self.path(rel_path).as_posix(),
                ]
            )
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to read the timestamp of file '{rel_path}'!")
            raise excp
        return int(stdout.strip())

    @overload
    def read_file(
        self,
        rel_path: str | Path,
        encoding: str = "utf-8",
    ) -> str: ...

    @overload
    def read_file(
        self,
        rel_path: str | Path,
        encoding: None,
    ) -> bytes: ...

    def read_file(
        self,
        rel_path: str | Path,
        encoding: str | None = "utf-8",
    ) -> str | bytes:
        """Read a file as the site user."""
        return read_file(self.path(rel_path), encoding=encoding, sudo=True, substitute_user=self.id)

    def delete_file(self, rel_path: str | Path) -> None:
        try:
            _ = self.run(["rm", "-f", self.path(rel_path).as_posix()])
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to delete file '{rel_path}'!")
            raise excp

    def move_file(self, src_rel_path: str | Path, dst_rel_path: str | Path) -> None:
        """Move a file from one path to another within the site.

        Note - directories mentioned within `dst_rel_path` must exist for successful operation!
        """
        try:
            _ = self.run(
                ["mv", self.path(src_rel_path).as_posix(), self.path(dst_rel_path).as_posix()]
            )
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to move file from '{src_rel_path}' to '{dst_rel_path}'!")
            raise excp

    def delete_dir(self, rel_path: str | Path) -> None:
        try:
            _ = self.run(["rm", "-rf", self.path(rel_path).as_posix()])
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to delete directory '{rel_path}'!")
            raise excp

    def write_file(
        self,
        rel_path: str | Path,
        content: bytes | str,
    ) -> None:
        """Write a file as the site user."""
        write_file(self.path(rel_path), content, sudo=True, substitute_user=self.id)

    def create_rel_symlink(self, link_rel_target: str | Path, rel_link_name: str) -> None:
        try:
            _ = self.run(["ln", "-s", Path(link_rel_target).as_posix(), rel_link_name])
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to create symlink from {rel_link_name} to ./{link_rel_target}!")
            raise excp

    def resolve_path(self, rel_path: str | Path) -> Path:
        try:
            stdout = self.check_output(["readlink", "-e", self.path(rel_path).as_posix()])
        except subprocess.CalledProcessError as excp:
            excp.add_note(f"Failed to read symlink at {rel_path}!")
            raise excp
        return Path(stdout.strip())

    def file_exists(self, rel_path: str | Path, strict: bool = False) -> bool:
        """Check whether file exists within the site.

        `strict` can be used to validate files with non-zero sizes.
        """
        option = "-s" if strict else "-e"
        p = self.run(["test", option, self.path(rel_path).as_posix()], check=False)
        return p.returncode == 0

    def is_file(self, rel_path: str | Path) -> bool:
        return self.run(["test", "-f", self.path(rel_path).as_posix()], check=False).returncode == 0

    def is_dir(self, rel_path: str | Path) -> bool:
        return self.run(["test", "-d", self.path(rel_path).as_posix()], check=False).returncode == 0

    def file_mode(self, rel_path: str | Path) -> int:
        return int(
            self.check_output(["stat", "-c", "%f", self.path(rel_path).as_posix()]).rstrip(),
            base=16,
        )

    def inode(self, rel_path: str | Path) -> int:
        return int(self.check_output(["stat", "-c", "%i", self.path(rel_path).as_posix()]).rstrip())

    def makedirs(self, rel_path: str | Path) -> None:
        makedirs(self.path(rel_path), sudo=True, substitute_user=self.id)

    def reset_admin_password(self, new_password: str | None = None) -> None:
        self.run(["cmk-passwd", "-i", ADMIN_USER], input_=new_password or self.admin_password)

    def listdir(self, rel_path: str | Path) -> list[str]:
        output = self.check_output(["ls", "-1", self.path(rel_path).as_posix()])
        return output.strip().split("\n") if output else []

    def system_temp_dir(self) -> Iterator[str]:
        stdout = self.check_output(["mktemp", "-d", "cmk-system-test-XXXXXXXXX", "-p", "/tmp"])
        path = stdout.strip()

        try:
            yield path
        finally:
            try:
                _ = self.run(["rm", "-rf", path])
            except subprocess.CalledProcessError as excp:
                excp.add_note(f"Failed to delete directory '{path}'!")
                raise excp

    def cleanup_if_wrong_version(self) -> None:
        if not self.exists():
            return

        if self.current_version_directory() == self._package.version_directory():
            return

        # Now cleanup!
        self.rm()

    def current_version_directory(self) -> str:
        return os.path.split(os.readlink("/omd/sites/%s/version" % self.id))[-1]

    @tracer.instrument("Site.install_cmk")
    def install_cmk(self) -> None:
        """Install the Checkmk version of the site if it is not installed already."""
        if not self._package.is_installed():
            logger.info(
                "Installing Checkmk version %(version_directory)s",
                {"version_directory": self._package.version_directory()},
            )
            try:
                _ = run(
                    [
                        f"{repo_path()}/scripts/run-uvenv",
                        f"{repo_path()}/tests/scripts/install-cmk.py",
                    ],
                    env={
                        **os.environ,
                        ENV_VAR_VERSION: self.version.version,
                        ENV_VAR_EDITION: self.edition.short,
                    },
                )
                logger.info(
                    "Checkmk package '%(omd_version)s' built using commit: '%(commit_hash)s'",
                    {
                        "omd_version": self._package.omd_version(),
                        "commit_hash": self._package.commit_hash,
                    },
                )
            except subprocess.CalledProcessError as excp:
                excp.add_note("Execute 'tests/scripts/install-cmk.py' manually to debug the issue.")
                excp.add_note(excp.stdout)
                excp.add_note(excp.stderr)
                if excp.returncode == 22:
                    raise RuntimeError(
                        f"Checkmk package '{self._package}' could not be installed!"
                    ) from excp
                if excp.returncode == 11:
                    raise FileNotFoundError(
                        f"Checkmk package '{self._package}' could not be downloaded!"
                    ) from excp
                raise excp

    @tracer.instrument("Site.uninstall_cmk")
    def uninstall_cmk(self) -> None:
        """Uninstall the Checkmk package corresponding to the site, if it was not preinstalled."""
        if self.exists() and self._package.version == self.version:
            raise RuntimeError(
                f"Site {self.id} is currently running with cmk version "
                f"{self.version.version}. Please remove or update the site before "
                f"uninstalling the cmk package."
            )
        if self._package.is_installed() and not self._package_was_preinstalled:
            logger.info(
                "Uninstalling Checkmk package %(version_directory)s",
                {"version_directory": self._package.version_directory()},
            )
            try:
                _ = run(
                    [
                        f"{repo_path()}/scripts/run-uvenv",
                        f"{repo_path()}/tests/scripts/install-cmk.py",
                        "--uninstall",
                    ],
                    env={
                        **os.environ,
                        ENV_VAR_VERSION: self.version.version,
                        ENV_VAR_EDITION: self.edition.short,
                    },
                )
            except subprocess.CalledProcessError as excp:
                excp.add_note(
                    "Execute 'tests/scripts/install-cmk.py --uninstall' manually to debug the issue."
                )
                if excp.returncode == 22:
                    raise RuntimeError(
                        f"Package '{self._package}' could not be uninstalled!"
                    ) from excp
                raise excp
            output = run(
                ["ls", "-laR", self._package.version_path()], check=False, sudo=True
            ).stdout
            remaining_files = [_ for _ in output.strip().split("\n") if _]
            if remaining_files:
                raise RuntimeError(
                    f"Package '{self._package}' is still installed, "
                    "even though the uninstallation was completed with RC=0!"
                    f"Remaining files: {remaining_files}"
                )

    @tracer.instrument("Site.create")
    def create(self) -> None:
        self.install_cmk()

        if not self.reuse and self.exists():
            raise Exception("The site %s already exists." % self.id)

        if not self.exists():
            logger.info('Creating site "%(site_id)s"', {"site_id": self.id})
            completed_process = run(
                (
                    [
                        "omd",
                        "-V",
                        self._package.version_directory(),
                        "create",
                        "--admin-password",
                        self.admin_password,
                        "--apache-reload",
                        self.id,
                    ]
                ),
                check=False,
                sudo=True,
            )
            if completed_process.returncode:
                raise RuntimeError(completed_process.stderr)
            if not self.exists():
                raise RuntimeError(f"Site {self.id} was not created!")

            self._ensure_sample_config_is_present()
            # This seems to cause an issue with GUI and XSS crawl (they take too long or seem to
            # hang) job. Disable as a quick fix. We may have to parametrize this per job type.
            # self._set_number_of_apache_processes()
            if not self.edition.is_community_edition():
                self._set_number_of_cmc_helpers()
                self._enable_cmc_core_dumps()
                self._enable_cmc_debug_logging()
                self._enable_cmc_tooling(tool=None)
                self._disable_cmc_log_rotation()
                self._enable_liveproxyd_debug_logging()
            self._enable_mkeventd_debug_logging()
            self._enable_gui_debug_logging()
            self._tune_nagios()

        # The tmpfs is already mounted during "omd create". We have just created some
        # Checkmk configuration files and want to be sure they are used once the core
        # starts.
        self._update_cmk_core_config()
        self.disable_tmpfs_on_k8s()

        self.openapi.port = self.apache_port
        # set the sites timezone according to TZ
        self.set_timezone(os.getenv("TZ", "UTC"))

        self._disable_autostart()

    def _ensure_sample_config_is_present(self) -> None:
        if missing_files := self._missing_but_required_wato_files():
            raise Exception(
                "Sample config was not created by post create hook "
                "01_create-sample-config.py (Missing files: %s)" % missing_files
            )

    def _missing_but_required_wato_files(self) -> list[str]:
        required_files = [
            "etc/check_mk/conf.d/wato/rules.mk",
            "etc/check_mk/multisite.d/wato/tags.mk",
            "etc/check_mk/conf.d/wato/global.mk",
        ]

        missing = []
        for f in required_files:
            if not self.file_exists(f):
                missing.append(f)
        return missing

    def _update_cmk_core_config(self) -> None:
        logger.info("Updating core configuration...")
        _ = self.run(["cmk", "-U"])

    def _enable_liveproxyd_debug_logging(self) -> None:
        self.makedirs("etc/check_mk/liveproxyd.d")
        # 15 = verbose
        # 10 = debug
        self.write_file(
            "etc/check_mk/liveproxyd.d/logging.mk", "liveproxyd_log_levels = {'cmk.liveproxyd': 15}"
        )

    def _enable_mkeventd_debug_logging(self) -> None:
        self.makedirs("etc/check_mk/mkeventd.d")
        self.write_file(
            "etc/check_mk/mkeventd.d/logging.mk",
            "log_level = %r\n"
            % {
                "cmk.mkeventd": 10,
                "cmk.mkeventd.EventServer": 10,
                "cmk.mkeventd.EventServer.snmp": 10,
                "cmk.mkeventd.EventStatus": 10,
                "cmk.mkeventd.StatusServer": 10,
                "cmk.mkeventd.lock": 20,
            },
        )

    def _enable_cmc_tooling(self, tool: Literal["helgrind", "memcheck"] | None) -> None:
        if not tool:
            return

        if not os.path.exists("/opt/bin/valgrind"):
            logger.warning("WARNING: /opt/bin/valgrind does not exist. Skip enabling it.")
            return

        self.write_file(
            "etc/default/cmc",
            f'CMC_DAEMON_PREPEND="/opt/bin/valgrind --tool={tool} --quiet '
            f'--log-file=$OMD_ROOT/var/log/cmc-{tool}.log"\n',
        )

    def _set_number_of_apache_processes(self) -> None:
        self.makedirs("etc/apache/conf.d")
        self.write_file(
            "etc/apache/conf.d/tune-server-pool.conf",
            "\n".join(  # noqa: FLY002
                [
                    "MinSpareServers 1",
                    "MaxSpareServers 2",
                    "ServerLimit 5",
                    "MaxClients 5",
                ]
            ),
        )

    def _set_number_of_cmc_helpers(self) -> None:
        self.makedirs("etc/check_mk/conf.d")
        self.write_file(
            "etc/check_mk/conf.d/cmc-helpers.mk",
            "\n".join(  # noqa: FLY002
                [
                    "cmc_check_helpers = 2",
                    "cmc_fetcher_helpers = 2",
                    "cmc_checker_helpers = 2",
                ]
            ),
        )

    def _enable_cmc_core_dumps(self) -> None:
        self.makedirs("etc/check_mk/conf.d")
        self.write_file("etc/check_mk/conf.d/cmc-core-dumps.mk", "cmc_dump_core = True\n")

    def _enable_cmc_debug_logging(self) -> None:
        self.makedirs("etc/check_mk/conf.d")
        self.write_file(
            "etc/check_mk/conf.d/cmc-debug-logging.mk",
            "cmc_log_levels = %r\n"
            % {
                "cmk.alert": 7,
                "cmk.carbon": 7,
                "cmk.core": 7,
                "cmk.downtime": 7,
                "cmk.helper": 6,
                "cmk.livestatus": 7,
                "cmk.notification": 7,
                "cmk.rrd": 7,
                "cmk.influxdb": 7,
                "cmk.smartping": 7,
            },
        )

    def _disable_cmc_log_rotation(self) -> None:
        self.makedirs("etc/check_mk/conf.d")
        self.write_file(
            "etc/check_mk/conf.d/cmc-log-rotation.mk",
            "cmc_log_rotation_method = 4\ncmc_log_limit = 1073741824\n",
        )

    def _enable_gui_debug_logging(self) -> None:
        self.makedirs("etc/check_mk/multisite.d")
        # 10: debug
        # 15: verbose
        # 20: informational
        # 30: warning (default)
        self.write_file(
            "etc/check_mk/multisite.d/logging.mk",
            "log_levels = %r\n"
            % {
                "cmk.web": 15,
                "cmk.web.ldap": 15,
                "cmk.web.saml2": 15,
                "cmk.web.auth": 15,
                "cmk.web.bi.compilation": 15,
                "cmk.automations": 15,
                "cmk.web.background-job": 15,
                "cmk.web.ui-job-scheduler": 10,
            },
        )

    def _tune_nagios(self) -> None:
        self.write_file(
            "etc/nagios/nagios.d/zzz-test-tuning.cfg",
            # We need to observe these entries with WatchLog for our tests
            "log_passive_checks=1\n"
            # We want nagios to process queued external commands as fast as possible.  Even if we
            # set command_check_interval to -1, nagios is doing some sleeping in between the
            # command processing. We reduce the sleep time here to make it a little faster.
            "service_inter_check_delay_method=n\n"
            "host_inter_check_delay_method=n\n"
            "sleep_time=0.05\n"
            # WatchLog is not able to handle log rotations. Disable the rotation during tests.
            "log_rotation_method=n\n",
        )

    @tracer.instrument("Site.rm")
    def rm(self, site_id: str | None = None) -> None:
        # Wait a bit to avoid unnecessarily stress testing the site.
        site_id = site_id or self.id
        logger.info('Removing site "%(site_id)s"...', {"site_id": site_id})
        time.sleep(1)

        def _rm_successful() -> bool:
            try:
                process = run(
                    [
                        "omd",
                        "-f",
                        "rm",
                        "--apache-reload",
                        "--kill",
                        site_id,
                    ],
                    sudo=True,
                )
            except subprocess.CalledProcessError:
                return False
            return process.returncode == 0

        # wait for 5 mins until TimeoutError is raised.
        wait_until(
            _rm_successful, interval=30, timeout=300, condition_name=f"Deletion of site: {site_id}"
        )

    @tracer.instrument("Site.start")
    def start(self) -> None:
        if not self.is_running():
            logger.info("Starting site")
            # start the site and ensure it's fully running (including all services)
            self.omd("start", check=True)
            # "omd start" returns before all services report themselves as running;
            # ensure_running() polls the status and collects diagnostics if it never settles.
            self.ensure_running()
        else:
            logger.info("Site is already running")

        if os.environ.get("POD_LABEL"):
            # on k8s there is no need to have an mounted overlay filesystem
            return

        if not self.path("tmp").is_mount():
            raise RuntimeError(
                "The site does not have a tmpfs mounted! We require this for good performing tests"
            )

    @tracer.instrument("Site.stop")
    def stop(self) -> None:
        """Stop the site and wait until all of its services are down.

        Raises:
            TimeoutError: If the site is still (partially) running once the wait is over. The
                services and processes keeping it alive are attached to the error.
        """
        if self.is_stopped():
            return  # Nothing to do
        logger.info("Stopping site")

        logger.debug("= BEGIN PROCESSES BEFORE =======================================")
        # "ps -fwwu <user>" exits 1 when the user owns no processes, which happens for a site
        # in transition. This listing is diagnostic only and must never fail a test.
        logger.debug(self._run_and_log_errors(["ps", "-fwwu", str(self.id)]))
        logger.debug("= END PROCESSES BEFORE =======================================")

        stop_exit_code = self.omd("stop").returncode
        if stop_exit_code != 0:
            logger.error("omd stop exit code: %(exit_code)d", {"exit_code": stop_exit_code})

        # logger.debug("= BEGIN PROCESSES AFTER STOP =======================================")
        # os.system("ps -fwwu %s" % self.id)
        # logger.debug("= END PROCESSES AFTER STOP =======================================")

        # "omd stop" returns before all services have terminated, so the status is polled
        # rather than sampled once.
        try:
            # Stopping a site with many services can take a while under load.
            self.wait_for_status_update(1, timeout=120)
        except TimeoutError as excp:
            # Last resort: report what the site claims about itself before giving up.
            excp.add_note(self._still_running_details())
            raise

        # let's ensure, that no more processes for the site are running (CMK-21668)
        # all site processes will be for some file below /omd/sites/<site_id>
        site_procs = get_processes_by_cmdline(f"omd/sites/{self.id}/")
        if site_procs:
            logger.warning(
                "processes still running after stopping the site %(site_id)s (only first 10):",
                {"site_id": self.id},
            )
            for proc in site_procs[:10]:
                logger.warning(
                    "  [%(pid)s] %(name)s: %(cmdline)s",
                    {
                        "pid": proc.pid,
                        "name": proc.info["name"],
                        "cmdline": proc.info["cmdline"],
                    },
                )
            # The option is declared by the cmk_package plugin, which this module
            # cannot reach for the parsed value.
            if "--ignore-running-procs" in sys.argv:
                return
            raise AssertionError(
                "Site '%s' has still %d processes running after stopping!"
                % (self.id, len(site_procs))
            )

    def _still_running_details(self) -> str:
        """Describe what keeps the site from stopping: its running services and the site
        user's processes."""
        try:
            services = ", ".join(
                sorted(
                    service
                    for service, status in self.get_omd_service_names_and_statuses().items()
                    if status == 0
                )
            )
        except (RuntimeError, ValueError) as excp:
            services = f"<unknown: {excp}>"
        try:
            processes = check_output(["ps", "-fwwu", str(self.id)], timeout=30)
        except (subprocess.SubprocessError, OSError) as excp:
            processes = f"<unavailable: {excp}>"
        return (
            f"Site {self.id} did not stop.\n"
            f"Still running: {services}\n"
            f"Processes of user {self.id}:\n{processes}"
        )

    def exists(self) -> bool:
        return os.path.exists("/omd/sites/%s" % self.id)

    @tracer.instrument("Site.ensure_running")
    def ensure_running(self) -> None:
        if self.is_running():
            self._failed_to_settle = False
        else:
            # A single "omd status" call can catch the site mid-transition. Give it a chance
            # to settle before tearing down the whole session. Once it failed to settle, do
            # not pay the budget again: ensure_running() is also called from "finally"
            # blocks which run while the session is already being torn down.
            if not self._failed_to_settle:
                try:
                    # Be generous: failing here ends the whole session, while waiting on a
                    # merely slow site costs seconds. The latch below caps this at one wait.
                    self._wait_until_running(timeout=120, stopped_timeout=10)
                    return
                except TimeoutError:
                    self._failed_to_settle = True
                    logger.exception(
                        "Site %(site_id)s did not reach a running state", {"site_id": self.id}
                    )
            # "omd status" exits non-zero for a site which is not fully running, so its
            # output has to be collected without failing on the exit code.
            omd_status_output = self._run_and_log_errors(["omd", "status"])
            ps_output = self._run_and_log_errors(["ps", "-ef"])
            self.save_results()

            write_file(ps_output_file := self.result_dir / "processes.out", ps_output, sudo=True)

            self.report_crashes()

            pytest.exit(
                "Site was not running completely while it should be! Enforcing stop.\n\n"
                f"Output of omd status:\n{omd_status_output!r}\n\n"
                f'See "{ps_output_file}" for full "ps -ef" output!',
                returncode=1,
            )

    def is_running(self) -> bool:
        return self.omd("status").returncode == 0

    def wait_until_api_ready(self, timeout: float = 60) -> None:
        """Wait until the site's REST API is actually responsive.

        Right after `start()` (e.g. following an update), `omd status` can already report all
        processes as running while the web server is still warming up - a fresh worker process
        can even crash and get replaced. Poll a cheap endpoint here so callers that immediately
        depend on the REST API (like activating changes) don't race that startup window.
        """

        def _api_reachable() -> bool:
            try:
                response = self.openapi.get(
                    "/domain-types/activation_run/collections/pending_changes"
                )
            except requests.exceptions.ConnectionError as exc:
                logger.warning("Site %s API not reachable yet: %s", self.id, exc)
                return False
            if not response.ok:
                logger.warning(
                    "Site %s API not ready yet: [%d] %s",
                    self.id,
                    response.status_code,
                    response.text,
                )
                return False
            return True

        wait_until(
            _api_reachable, timeout=timeout, interval=1, condition_name=f"{self.id} API ready"
        )

    def wait_for_status_update(
        self,
        expected_status: int,
        timeout: float = 60,
        interval: float = 2,
    ) -> None:
        """Wait until "omd status" reports the expected status.

        Starting and stopping a site is not atomic: "omd status" can report a site as
        partially running for a while after "omd start"/"omd stop" returned.
        """
        wait_until(
            lambda: self.omd("status").returncode == expected_status,
            timeout=timeout,
            interval=interval,
            condition_name=f"Site {self.id} reaching omd status {expected_status}",
        )

    def _wait_until_running(
        self, timeout: float, stopped_timeout: float, interval: float = 2
    ) -> None:
        """Wait until "omd status" reports the site as fully running (status 0).

        A partially running site (status 2) is still starting or stopping and gets the full
        `timeout`. A fully stopped site (status 1) only gets `stopped_timeout`: a restart
        passes through that state briefly, but a site which stays stopped is not being
        started by anyone and can never reach status 0. Leaving status 1 restarts that budget.
        """
        deadline = time.monotonic() + timeout
        stopped_since: float | None = None
        while True:
            status = self.omd("status").returncode
            if status == 0:
                return
            now = time.monotonic()
            if status != 1:
                stopped_since = None
            elif stopped_since is None:
                stopped_since = now
            elif now - stopped_since > stopped_timeout:
                raise TimeoutError(
                    f"Site {self.id} stayed stopped (omd status 1) for {stopped_timeout} s"
                )
            if now > deadline:
                raise TimeoutError(
                    f"Site {self.id} did not reach omd status 0 within {timeout} s"
                    f" (last status: {status})"
                )
            time.sleep(interval)

    def activate_changes_and_wait_for_site_restart(
        self,
        timeout: int = 180,
        interval: int = 2,
        force_foreign_changes: bool = False,
    ) -> None:
        """Activate changes which require a site restart and wait until the site is
        fully running again.
        """
        # The activation may trigger a site restart that kills httpd before the
        # response is sent back. This is expected — proceed to wait for the site
        # to come back up.
        with suppress(requests.exceptions.ConnectionError):
            self.openapi.changes.activate(force_foreign_changes=force_foreign_changes)
        self.wait_for_site_restarting_changes_to_complete(timeout=timeout, interval=interval)

    def _get_activation_final_status(
        self, activation_id: str, timeout: int, interval: int = 2
    ) -> dict[str, Any] | None:
        """Poll get_activation_status until all per-site states are non-null.

        Returns the final status dict, or None if the activation was already cleaned up (404).
        Raises TimeoutError if finalization does not complete within *timeout* seconds.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                status = self.openapi.changes.get_activation_status(activation_id)
            except UnexpectedResponse as e:
                if e.status_code == HTTPStatus.NOT_FOUND:
                    logger.warning(
                        "_get_activation_final_status: activation %(activation_id)r not found (404) "
                        "— already cleaned up before final status could be read",
                        {"activation_id": activation_id},
                    )
                    return None
                raise
            logger.debug(
                "_get_activation_final_status: status for %(activation_id)r: %(status)s",
                {"activation_id": activation_id, "status": status},
            )
            status_per_site = status["extensions"].get("status_per_site", [])
            if status_per_site and all(s["state"] is not None for s in status_per_site):
                return status
            time.sleep(interval)
        raise TimeoutError(f"Activation {activation_id!r} did not finalize within {timeout}s")

    def wait_for_site_restarting_changes_to_complete(
        self, timeout: int = 180, interval: int = 2
    ) -> None:
        seen_activation_ids: set[str] = set()

        def _no_running_activations() -> bool:
            try:
                response = self.openapi.changes.session.get(
                    "/domain-types/activation_run/collections/running"
                )
            except requests.exceptions.ConnectionError:
                logger.debug(
                    "wait_for_site_restarting_changes_to_complete: connection error while polling"
                )
                # The site restart triggered by the activation may kill httpd while we poll.
                return False
            if response.status_code != HTTPStatus.OK:
                logger.info(
                    "wait_for_site_restarting_changes_to_complete: unexpected status %d",
                    response.status_code,
                )
                return False
            running = response.json()["value"]
            logger.debug(
                "wait_for_site_restarting_changes_to_complete: running entries: %(entries)s",
                {
                    "entries": [
                        {"id": e["id"], "is_running": e["extensions"]["is_running"]}
                        for e in running
                    ]
                },
            )
            seen_activation_ids.update(
                entry["id"] for entry in running if entry["extensions"]["is_running"]
            )
            return bool(seen_activation_ids) and not any(
                entry["extensions"]["is_running"] for entry in running
            )

        wait_until(
            _no_running_activations,
            timeout=timeout,
            interval=interval,
            condition_name="no running activations",
        )

        logger.debug(
            "wait_for_site_restarting_changes_to_complete: seen activation IDs: %(activation_ids)s",
            {"activation_ids": seen_activation_ids},
        )
        if len(seen_activation_ids) != 1:
            raise RuntimeError(f"Expected exactly one activation, got: {seen_activation_ids}")
        (activation_id,) = seen_activation_ids

        final_status = self._get_activation_final_status(activation_id, timeout, interval)
        if final_status is not None:
            logger.debug(
                "wait_for_site_restarting_changes_to_complete: final status for %(activation_id)r: %(final_status)s",
                {"activation_id": activation_id, "final_status": final_status},
            )
            not_succeeded_sites = [
                status
                for status in final_status["extensions"].get("status_per_site", [])
                if status["state"] != "success"
            ]
            if not_succeeded_sites:
                raise AssertionError(
                    f"Activation {activation_id!r} did not succeed on all sites: "
                    f"{not_succeeded_sites}"
                )
        self.wait_for_status_update(0, timeout, interval)

    def get_omd_service_names_and_statuses(self, service: str = "") -> dict[str, int]:
        """
        Return all service names and their statuses for the given site.
        """
        # Get all service names from 'omd status --bare <service>' command.
        cmd = ["status", "--bare"]
        if service:
            cmd.append(service)
        p = self.omd(*cmd, check=False)
        services = {}
        for line in p.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] != "OVERALL":
                try:
                    services[parts[0]] = int(parts[1])
                except ValueError as e:
                    raise ValueError(
                        f"Expected status code to be an integer for service {parts[0]}"
                    ) from e
        if not services:
            raise RuntimeError(
                f"No status found for '{' '.join(cmd)}'!\nSTDOUT:\n{p.stdout}\n",
                f"STDERR:\n{p.stderr}\n",
            )
        return services

    def get_init_status(self, service: str) -> int:
        """Return the exit code of the service's init script for "status".

        Unlike 'omd status --bare', this also reports 5 (unused), which omd leaves out.
        """
        return self.run(
            [(self.root / "etc/init.d" / service).as_posix(), "status"], check=False
        ).returncode

    def is_stopped(self) -> bool:
        # 0 -> fully running
        # 1 -> fully stopped
        # 2 -> partially running
        return self.omd("status").returncode == 1

    @contextmanager
    def omd_stopped(self) -> Iterator[None]:
        """Make sure the site is stopped in this context.

        Start it afterwards in case it was running before.
        Fails if the site is partially running to begin with.
        """
        # fail for partially running sites.
        if (omd_status := self.omd("status").returncode) not in (0, 1):
            raise RuntimeError(f"Site is only partially running (omd status: {omd_status})")

        if omd_status == 1:  # stopped anyway
            yield
            return

        self.omd("stop", check=True)
        try:
            yield
        finally:
            self.omd("start", check=True)

    @contextmanager
    def omd_config(self, setting: str, value: str) -> Iterator[None]:
        """Set an omd config value for a context.

        This context manager will leave the site with the omd config set to the value
        it was before, in the state that it was before (running / stopped).
        """
        if (current_value := self.get_config(setting)) == value:
            yield
            return

        with self.omd_stopped():
            self.omd("config", "set", setting, value, check=True)

        try:
            yield
        finally:
            with self.omd_stopped():
                self.omd("config", "set", setting, current_value, check=True)

    def disable_tmpfs_on_k8s(self) -> None:
        # a site inside a k8s pod cannot mount its tmpfs
        if os.environ.get("POD_LABEL"):
            self.stop()
            self.set_config("TMPFS", "off")

    def set_config(self, key: str, val: str, with_restart: bool = False) -> None:
        if self.get_config(key) == val:
            logger.info("omd config: %(key)s is already at %(value)r", {"key": key, "value": val})
            return

        if with_restart:
            logger.debug("Stopping site")
            self.stop()

        logger.info("omd config: Set %(key)s to %(value)r", {"key": key, "value": val})
        self.omd("config", "set", key, val, check=True)

        if with_restart:
            self.start()
            logger.debug("Started site")

    def get_config(self, key: str, default: str = "") -> str:
        process = self.omd("config", "show", key, check=True)
        logger.debug(
            "omd config: %(key)s is set to %(value)r",
            {"key": key, "value": (stdout := process.stdout.strip())},
        )
        if stderr := process.stderr:
            logger.error(stderr)
        return stdout.strip() or default

    def core_name(self) -> CMKCoreType:
        return CMKCoreType(self.omd("config", "show", "CORE", check=True).stdout.strip())

    def core_history_log(self) -> Path:
        core = self.core_name()
        if core == "nagios":
            return self.path("var/log/nagios.log")
        if core == "cmc":
            return self.path("var/check_mk/core/history")
        raise ValueError(f"Unhandled core: {core}")

    def core_history_log_timeout(self) -> int:
        return 10 if self.core_name() == "cmc" else 30

    def _create_automation_user(self, username: str) -> None:
        self._automation_secret = Password.random(24)
        if self.openapi.users.get(username):
            logger.info(
                "Reusing existing test-user: '%(username)s'; resetting password.",
                {"username": username},
            )
            self.run(
                ["bash", "-c", f'cmk-passwd "{username}" -i <<< "{self._automation_secret.raw}"']
            )
        else:
            logger.info("Creating test-user: '%(username)s'.", {"username": username})
            self.openapi.users.create(
                username=username,
                fullname="Automation user for tests",
                password=self._automation_secret.raw,
                email="automation@localhost",
                contactgroups=[],
                roles=["admin"],
                is_automation_user=True,
            )
        self.openapi.set_authentication_header(user=username, password=self._automation_secret.raw)
        self.openapi_agent_receiver.set_authentication_header_bearer(
            user=username, password=self._automation_secret.raw
        )

    @tracer.instrument("Site.prepare_for_tests")
    def prepare_for_tests(self) -> None:
        logger.info("Prepare for tests")
        username = AUTOMATION_USER
        self._create_automation_user(username)
        if self.enforce_english_gui:
            web = CMKWebSession(self)
            if not self.edition.is_cloud_edition():
                if not self.edition.is_community_edition():
                    self._skip_trial_mode_selection()
                web.login()
            self.enforce_non_localized_gui(web)
        self._add_wato_test_config()

    def _skip_trial_mode_selection(self) -> None:
        from nonfree_tests.testlib.system.licensing.trial_mode import (  # type: ignore[import-untyped, unused-ignore, import-not-found]  # ruff: ignore[import-outside-top-level]
            skip_trial_mode_selection,
        )

        skip_trial_mode_selection(self)

    # Add some test configuration that is not test specific. These settings are set only to have a
    # bit more complex Checkmk config.
    def _add_wato_test_config(self) -> None:
        # This entry is interesting because it is a check specific setting. These
        # settings are only registered during check loading. In case one tries to
        # load the config without loading the checks in advance, this leads into an
        # exception.
        # We set this config option here trying to catch this kind of issue.
        try:
            # Try to create the ruleset with the new API.
            self.openapi.rules.create(
                ruleset_name="fileinfo_groups",
                value={
                    "group_patterns": [
                        {
                            "group_name": "TESTGROUP",
                            "pattern_configs": {
                                "include_pattern": "*gwia*",
                                "exclude_pattern": "",
                            },
                        }
                    ],
                },
                folder="/",
            )
        except Exception:
            # Fallback to the old API in case the new API is not available.
            self.openapi.rules.create(
                ruleset_name="fileinfo_groups",
                value={"group_patterns": [("TESTGROUP", ("*gwia*", ""))]},
                folder="/",
            )

    def enforce_non_localized_gui(self, web: CMKWebSession) -> None:
        r = web.get("user_profile.py")
        if "Edit profile" not in r.text:
            raise RuntimeError(f"Unexpected user profile page. Body: {r.text}")

        if (user := self.openapi.users.get(ADMIN_USER)) is None:
            raise Exception("User cmkadmin not found!")
        user_spec, etag = user
        user_spec["language"] = "en"
        user_spec.pop("enforce_password_change", None)
        # TODO: DEPRECATED(18295) remove "mega_menu_icons"
        # Response contains "mega_menu_icons" AND "main_menu_icons" only _one_ is allowed in a request.
        user_spec["interface_options"].pop("mega_menu_icons", None)
        self.openapi.users.edit(ADMIN_USER, user_spec, etag)

        # Verify the language is as expected now
        r = web.get("user_profile.py", allow_redirect_to_login=True)
        if "Edit profile" not in r.text:
            raise RuntimeError(f"User profile page is still localized. Body: {r.text}")

    def send_traces_to_central_collector(self, endpoint: str) -> None:
        """Configure the site to send traces to our central collector"""
        logger.info(
            "Send traces to central collector (collector: %(endpoint)s)", {"endpoint": endpoint}
        )
        self.set_config("TRACE_SEND", "on")
        self.set_config("TRACE_SEND_TARGET", endpoint)

    def write_resource_config(self, extra_resource_attributes: Mapping[str, str]) -> None:
        self.write_file(
            "etc/omd/resource_attributes_from_config.json",
            json.dumps(extra_resource_attributes) + "\n",
        )

    def open_livestatus_tcp(self, encrypted: bool) -> None:
        """This opens a currently free TCP port and remembers it in the object for later use
        Not free of races, but should be sufficient."""
        # Check if livestatus is already enabled and has correct TLS setting
        if self.get_config("LIVESTATUS_TCP").rstrip() == "on" and (
            self.get_config("LIVESTATUS_TCP_TLS", "off") == ("on" if encrypted else "off")
        ):
            return

        was_stopped = self.is_stopped()
        if not was_stopped:
            self.stop()
        self.set_config("LIVESTATUS_TCP", "on")
        self.gather_livestatus_port()
        self.set_config("LIVESTATUS_TCP_PORT", str(self._livestatus_port))
        # It might happen that OMD decides for another port (e.g. in case it is already in use).
        # So we need to read the port from the config again.
        self.gather_livestatus_port(from_config=True)
        self.set_config("LIVESTATUS_TCP_TLS", "on" if encrypted else "off")
        if not was_stopped:
            self.start()

    def gather_livestatus_port(self, from_config: bool = False) -> None:
        if from_config and (config_port := int(self.get_config("LIVESTATUS_TCP_PORT", "0"))):
            self._livestatus_port = config_port
        else:
            self._livestatus_port = self.get_free_port_from(9123)

    @staticmethod
    def get_free_port_from(port: int) -> int:
        used_ports = set()
        for cfg_path in Path("/omd/sites").glob("*/etc/omd/site.conf"):
            with cfg_path.open() as cfg_file:
                for line in cfg_file:
                    if line.startswith("CONFIG_LIVESTATUS_TCP_PORT="):
                        port = int(line.strip().split("=", 1)[1].strip("'"))
                        used_ports.add(port)

        while port in used_ports:
            port += 1

        logger.debug(
            "Livestatus ports already in use: %(used_ports)r, using port: %(port)d",
            {"used_ports": used_ports, "port": port},
        )
        return port

    def toggle_liveproxyd(self, enabled: bool = True) -> None:
        self.set_config("LIVEPROXYD", "on" if enabled else "off", with_restart=True)
        if self.file_exists("tmp/run/liveproxyd.pid") != enabled:
            raise RuntimeError(f"liveproxyd is not {'running' if enabled else 'stopped'}")

    def _disable_autostart(self) -> None:
        self.set_config("AUTOSTART", "off", with_restart=False)

    def save_results(self) -> None:
        if not (is_containerized() or self.result_dir_from_env):
            logger.info("Not copying results (not containerized and undefined RESULT_PATH)")
            return

        logger.info("Saving to %(result_dir)s", {"result_dir": self.result_dir})
        if self.path("junit.xml").exists():
            self._run_and_log_errors(
                ["cp", self.path("junit.xml").as_posix(), self.result_dir.as_posix()],
                "Saving junit.xml",
                sudo=True,
            )

        # Copy the *contents*: a plain "cp -r SRC DST" creates the copy the first time and
        # nests SRC inside it on a second save_results() for the same site.
        log_dir = self.result_dir / "log"
        makedirs(log_dir, sudo=True)
        self._run_and_log_errors(
            ["cp", "-rL", f"{self.path('var/log').as_posix()}/.", log_dir.as_posix()],
            "Saving var/log",
            sudo=True,
        )

        # Rename apache logs to get better handling by the browser when opening a log file
        for log_name in ("access_log", "error_log"):
            orig_log_path = self.result_dir / "log" / "apache" / log_name
            if self.file_exists(orig_log_path):
                # Still as root: the copies are handed to the test user only at the very end.
                _ = run(
                    [
                        "mv",
                        orig_log_path.as_posix(),
                        (orig_log_path.parent / log_name.replace("_", ".")).as_posix(),
                    ],
                    sudo=True,
                )

        for nagios_log_path in glob.glob(self.path("var/nagios/*.log").as_posix()):
            self._run_and_log_errors(
                ["cp", nagios_log_path, (self.result_dir / "log").as_posix()],
                f"Saving {nagios_log_path}",
                sudo=True,
            )

        core_dir = self.result_dir / self.core_name()
        makedirs(core_dir, sudo=True)

        if self.file_exists(self.core_history_log()):
            self._run_and_log_errors(
                ["cp", self.core_history_log().as_posix(), (core_dir / "history").as_posix()],
                "Saving the core history log",
                sudo=True,
            )

        if self.file_exists("var/check_mk/core/core"):
            self._run_and_log_errors(
                [
                    "cp",
                    self.path("var/check_mk/core/core").as_posix(),
                    (core_dir / "core_dump").as_posix(),
                ],
                "Saving the core dump",
                sudo=True,
            )

        makedirs(self.crash_archive_dir, sudo=True)
        self._run_and_log_errors(
            [
                "cp",
                "-r",
                f"{self.crash_report_dir.as_posix()}/.",
                self.crash_archive_dir.as_posix(),
            ],
            "Saving the crash reports",
            sudo=True,
        )

        if self.file_exists("var/check_mk/background_jobs"):
            background_jobs_dir = self.result_dir / "background_jobs"
            makedirs(background_jobs_dir, sudo=True)
            self._run_and_log_errors(
                [
                    "cp",
                    "-r",
                    f"{self.path('var/check_mk/background_jobs').as_posix()}/.",
                    background_jobs_dir.as_posix(),
                ],
                "Saving the background jobs",
                sudo=True,
            )

        # Change ownership of all copied files to the user that executes the test. Results
        # nobody can read afterwards are as useless as no results, so this one may fail loudly.
        _ = run(
            ["chown", "-R", f"{os.getuid()}:{os.getgid()}", self.result_dir.as_posix()],
            sudo=True,
        )

        # Rename files to get better handling by the browser when opening a crash file
        for crash_info in self.crash_archive_dir.glob("**/crash.info"):
            crash_json = crash_info.parent / (crash_info.stem + ".json")
            try:
                crash_info.rename(crash_json)
            except OSError as excp:
                logger.warning(
                    "Renaming %(crash_info)s failed and is skipped: %(error)s",
                    {"crash_info": crash_info, "error": excp},
                )

    def crash_reports_dirs(self) -> list[Path]:
        return [
            self.crash_report_dir / crash_type / crash_id
            for crash_type in self.listdir(self.crash_report_dir)
            for crash_id in self.listdir(self.crash_report_dir / crash_type)
        ]

    def report_crashes(self, ignore_bakery_crashes: bool = False) -> None:
        logger.debug("Checking crash reports for site %(site_id)s", {"site_id": self.id})
        for crash_dir in self.crash_reports_dirs():
            if crash_dir in self.known_crashes:
                continue
            self.known_crashes.add(crash_dir)
            crash_file = crash_dir / "crash.info"
            try:
                crash = json.loads(self.read_file(crash_file))
            except Exception:
                pytest_check.fail(f"Crash report detected!\nSee {crash_dir} for more details.")
                continue
            crash_type = crash.get("exc_type", "")
            crash_detail = crash.get("exc_value", "")
            # Most redis-py messages do not name redis ("max number of clients
            # reached.", "Error 32 while writing to socket. Broken pipe.", "Timeout
            # reading from socket"), so the exception is attributed via its traceback
            # instead. Every ignored crash still has to point at redis one way or the
            # other, so unrelated connection errors keep failing their test.
            if re.search("ConnectionError|TimeoutError", crash_type) and (
                re.search("redis", crash_detail)
                or any(
                    re.search("site-packages/redis/", str(frame[0]))
                    for frame in crash.get("exc_traceback") or ()
                    if frame
                )
            ):
                logger.warning("Ignored crash report. See CMK-38006")
                continue
            if re.search("KeyError", crash_type) and re.search("all_hosts", crash_detail):
                logger.warning("Ignored crash report. See CMK-29702")
                continue
            if re.search("systime", crash_detail):
                logger.warning("Ignored crash report. See CMK-20674")
                continue
            if crash_type == "BrokenPipeError" and any(
                "cmk-create-rrd" in arg for arg in crash.get("details", {}).get("argv", [])
            ):
                # cmc closes the RRD helper's stdout pipe during shutdown (e.g. the core
                # restart that follows a site update); the helper's os.write then raises
                # BrokenPipeError, which the generic handler turns into a crash report.
                # Assumed benign - to be confirmed by the component team. See CMK-35802.
                logger.warning("Ignored crash report. See CMK-35802")
                continue
            if re.search(
                r"Error creating configuration: \[Errno 2\] No such file or directory: "
                r"'[^']*/var/check_mk/discovered_host_labels/[^']*\.mk'",
                crash_detail,
            ):
                # The hourly cleanup of discovered host labels deletes label files while the core
                # configuration is created from them.
                logger.warning("Ignored crash report due to known race. See CMK-42100")
                continue
            if re.search("Licensed phase: too many services.", crash_detail):
                logger.warning("Ignored crash report due to license violation!")
                continue
            if ignore_bakery_crashes and re.search(r"bake-agents|bake_agents", crash_detail):
                logger.warning("Ignored bakery crash report (package contains faked artifacts)")
                continue
            pytest_check.fail(
                f"Crash report detected! {crash_type}: {crash_detail}.\n"
                f"Crash details:\n{json.dumps(crash, indent=4)}\n"
                f"See {crash_file} for more details."
            )

    @property
    def result_dir_from_env(self) -> Path | None:
        return (
            Path(env_result_path) / self.id
            if (env_result_path := os.getenv("RESULT_PATH"))
            else None
        )

    @property
    def result_dir(self) -> Path:
        return self.result_dir_from_env or (repo_path() / "results" / self.id)

    @property
    def crash_report_dir(self) -> Path:
        return self.root / "var" / "check_mk" / "crashes"

    @property
    def crash_archive_dir(self) -> Path:
        return self.result_dir / "crashes"

    @property
    def logs_dir(self) -> Path:
        return self.root / "var" / "log"

    def get_automation_secret(self) -> str:
        if self._automation_secret is None:
            raise RuntimeError("Automation user was not created yet")
        return self._automation_secret.raw

    def get_site_internal_secret(self) -> Secret:
        secret_path = "etc/site_internal.secret"
        secret = self.read_file(secret_path, encoding=None)

        if secret == b"":
            raise Exception("Failed to read secret from %s" % secret_path)

        return Secret(secret)

    @tracer.instrument("Site.activate_changes_and_wait_for_core_reload")
    def activate_changes_and_wait_for_core_reload(
        self,
        allow_foreign_changes: bool = False,
        reload_core_on_sites: Sequence[Site] = (),
        strict: bool = True,
    ) -> None:
        """Activate the pending changes and wait until the cores have reloaded.

        `reload_core_on_sites` lists the sites to wait for. It defaults to this site,
        which is all a single site needs. In a distributed setup, list every site that
        gets changes: one activation covers them all, so calling this again for the
        other site finds nothing pending and waits for nothing.

        `strict` asserts having no pending changes after the activation.
        """
        logger.info("Activate changes and wait for reload...")
        self.ensure_running()
        try:
            sites = tuple(reload_core_on_sites) or (self,)

            logger.debug("Getting old program start")
            program_starts = [
                (site, site.live.query_value("GET status\nColumns: program_start\n"))
                for site in sites
            ]

            for site in sites:
                self._log_replication_state(site)

            changed = self.openapi.changes.activate_and_wait_for_completion(
                force_foreign_changes=allow_foreign_changes, strict=strict
            )
            if changed:
                for site, old_t in program_starts:
                    logger.info("Waiting for core reload of: %(site_id)s", {"site_id": site.id})
                    site.wait_for_core_reloaded(old_t)
        finally:
            self.ensure_running()

    @staticmethod
    def _log_replication_state(site: Site) -> None:
        """Log the site's replication files and refuse to activate over a running activation."""
        logger.debug("Read replication changes of site")
        base_dir = site.path("var/check_mk/wato").as_posix()
        for path in glob.glob(base_dir + "/replication_*"):
            logger.debug("Replication file: %(path)r", {"path": path})
            with suppress(FileNotFoundError):
                logger.debug(site.read_file(base_dir + "/" + os.path.basename(path)))

        for status_path in glob.glob(base_dir + "/replication_status_*"):
            logger.debug("Replication status file: %(status_path)r", {"status_path": status_path})
            with suppress(FileNotFoundError):
                changes = ast.literal_eval(
                    site.read_file(base_dir + "/" + os.path.basename(status_path))
                )
                if changes.get("current_activation") is not None:
                    raise RuntimeError(
                        "A previous activation is still running. Does the wait work?"
                    )

    def is_global_flag_enabled(self, column: str) -> bool:
        return self._get_global_flag(column) == 1

    def is_global_flag_disabled(self, column: str) -> bool:
        return self._get_global_flag(column) == 0

    def _get_global_flag(self, column: str) -> bool:
        return bool(self.live.query_value(f"GET status\nColumns: {column}\n") == 1)

    def stop_host_checks(self) -> None:
        logger.info("Stopping execution of host-checks...")
        self.live.command("STOP_EXECUTING_HOST_CHECKS")
        wait_until(
            lambda: self.is_global_flag_disabled("execute_host_checks"), timeout=60, interval=1
        )

    def start_host_checks(self) -> None:
        logger.info("Starting execution of host-checks...")
        self.live.command("START_EXECUTING_HOST_CHECKS")
        wait_until(
            lambda: self.is_global_flag_enabled("execute_host_checks"), timeout=60, interval=1
        )

    def stop_active_services(self) -> None:
        logger.info("Stopping execution of active services...")
        self.live.command("STOP_EXECUTING_SVC_CHECKS")
        wait_until(
            lambda: self.is_global_flag_disabled("execute_service_checks"), timeout=60, interval=1
        )

    def start_active_services(self) -> None:
        logger.info("Starting execution of active services...")
        self.live.command("START_EXECUTING_SVC_CHECKS")
        wait_until(
            lambda: self.is_global_flag_enabled("execute_service_checks"), timeout=60, interval=1
        )

    def read_global_settings(self, relative_path: Path) -> dict[str, object]:
        global_settings: dict[str, object] = {}
        exec(self.read_file(relative_path), {}, global_settings)
        return global_settings

    def write_global_settings(
        self,
        relative_path: Path,
        global_settings: Mapping[str, object],
    ) -> None:
        self.write_file(
            relative_path,
            "".join(f"{key} = {repr(val)}\n" for key, val in global_settings.items()),
        )

    def update_global_settings(self, relative_path: Path, update: dict[str, object]) -> None:
        self.write_global_settings(
            relative_path,
            self.read_global_settings(relative_path) | update,
        )

    def read_site_specific_settings(
        self, relative_path: Path
    ) -> dict[str, dict[str, dict[str, object]]]:
        site_specific_settings: dict[str, dict[str, dict[str, object]]] = {"sites": {}}
        exec(self.read_file(relative_path), {}, site_specific_settings)
        return site_specific_settings

    def write_site_specific_settings(
        self,
        relative_path: Path,
        site_specific_settings: Mapping[str, Mapping[str, object]],
    ) -> None:
        self.write_file(
            relative_path,
            "\n".join(f"{key} = {repr(val)}" for key, val in site_specific_settings.items()),
        )

    def update_site_specific_settings(
        self, relative_path: Path, update: Mapping[str, Mapping[str, object]]
    ) -> None:
        current_settings = self.read_site_specific_settings(relative_path)
        for site_id, updated_site_settings in update.items():
            if site_id not in current_settings["sites"]:
                current_settings["sites"][site_id] = {}
            current_settings["sites"][site_id].update(updated_site_settings)

        self.write_site_specific_settings(relative_path, current_settings)

    @contextmanager
    def backup_and_restore_files(self, files: list[Path]) -> Iterator[None]:
        """Backup file(s) when entering the context and restore them when exiting.

        Args:
            files: List of files to be backed up.
                Files are assumed to be relative to the site's root directory.
        """
        list_of_files = ", ".join(map(str, files))
        logger.info("Backup files: '%(files)s'", {"files": list_of_files})
        backup = {file: self.read_file(file) for file in files}
        try:
            yield
        finally:
            logger.info("Restore files: '%(files)s'", {"files": list_of_files})
            for file, content in backup.items():
                self.write_file(rel_path=file, content=content)
            self.openapi.changes.activate_and_wait_for_completion()

    def get_host_and_service_count(self) -> tuple[int, int]:
        """Helper function to get the count of hosts and services on a site.
        In case if connected remote site(s) exist(s), the hosts and services from it are also
        included into counts on central site.
        """
        host_names, services = self._get_existing_hosts_and_services()
        logger.debug(
            "Found %(host_count)s hosts on %(site_id)s site: %(host_names)s",
            {"host_count": len(host_names), "site_id": self.id, "host_names": host_names},
        )
        logger.debug(
            "Found %(service_count)s services on %(site_id)s site: %(services)s",
            {"service_count": len(services), "site_id": self.id, "services": services},
        )
        return len(host_names), len(services)

    def _get_existing_hosts_and_services(self) -> tuple[list[str], list[dict[str, Any]]]:
        """Helper function to get the existing hosts and services on a site.
        In case if connected remote site(s) exist(s), the hosts and services from it are also
        included into result lists on central site.
        """
        logger.info("Check for existing hosts on a site")
        host_names = self.openapi.hosts.get_all_names()
        total_services = []
        if host_names:
            logger.info(
                "Found %(host_count)d existing hosts on a site: %(host_names)s",
                {"host_count": len(host_names), "host_names": host_names},
            )
            logger.info("Check how many services are configured on the existing hosts")
            for host_name in host_names:
                services = self.openapi.services.get_host_services(host_name)
                service_count = len(services)
                total_services += services
                logger.info(
                    "Host '%(host_name)s' has %(service_count)d services configured",
                    {"host_name": host_name, "service_count": service_count},
                )
        else:
            logger.info("No existing hosts found on %(site_id)s site", {"site_id": self.id})
            host_names = []
        if not total_services:
            logger.info("No existing services found on %(site_id)s site", {"site_id": self.id})
        else:
            logger.info(
                "Found a total of %(service_count)s existing services on %(site_id)s site",
                {"service_count": len(total_services), "site_id": self.id},
            )
        return host_names, total_services


@dataclass(frozen=True)
class GlobalSettingsUpdate:
    relative_path: Path
    update: dict[str, object]


class SiteFactory:
    """
    SiteFactory is a utility class for managing test sites in a Check_MK context.

    It supports creating, initializing, updating (both interactively and as a specific site user),
    copying, restoring, and removing sites - including multi-site environments.
    """

    _site_id_obj: ClassVar[Site | None] = None

    def __init__(
        self,
        package: CMKPackageInfo,
        prefix: str | None = None,
        update: bool = False,
        update_conflict_mode: str = "install",
        enforce_english_gui: bool = True,
        ignore_bakery_crashes: bool = False,
    ) -> None:
        self._package = package
        self._base_ident = prefix if prefix is not None else "s_%s_" % self.version.branch[:6]
        self._sites: dict[str, Site] = {}
        self._index = 1
        self._update = update
        self._update_conflict_mode = update_conflict_mode
        self._enforce_english_gui = enforce_english_gui
        self._ignore_bakery_crashes = ignore_bakery_crashes

    @property
    def sites(self) -> Mapping[str, Site]:
        return self._sites

    @property
    def version(self) -> CMKVersion:
        return self._package.version

    @property
    def edition(self) -> TypeCMKEdition:
        return self._package.edition

    def get_site(self, name: str, create: bool = True, *, use_name_only: bool = False) -> Site:
        site = self._site_obj(name, use_name_only)
        if create:
            site.create()
        return site

    def initialize_site(
        self,
        site: Site,
        *,
        start: bool = True,
        init_livestatus: bool = True,
        prepare_for_tests: bool = True,
        activate_changes: bool = True,
        auto_restart_httpd: bool = False,
        tracing_config: TracingConfig = NO_TRACING,
    ) -> Site:
        if init_livestatus:
            site.open_livestatus_tcp(encrypted=False)
        if tracing_config.collect_traces:
            site.send_traces_to_central_collector(tracing_config.otlp_endpoint)
            if tracing_config.extra_resource_attributes:
                site.write_resource_config(tracing_config.extra_resource_attributes)

        if not start:
            return site

        site.start()

        if prepare_for_tests:
            site.prepare_for_tests()

        if activate_changes:
            # There seem to be still some changes that want to be activated
            # We created a user as AUTH_USER aka cmkadmin, meanwhile we are automationuser...
            site.activate_changes_and_wait_for_core_reload(allow_foreign_changes=True)

        if auto_restart_httpd:
            restart_httpd()

        logger.debug("Created site %(site_id)s", {"site_id": site.id})
        return site

    def get_existing_site(
        self,
        name: str,
        start: bool = True,
        init_livestatus: bool = True,
        *,
        use_name_only: bool = False,
    ) -> Site:
        site = self._site_obj(name, use_name_only)
        if site.exists() and init_livestatus:
            site.gather_livestatus_port(from_config=True)

        if not (site.exists() and start):
            return site

        site.start()

        logger.debug("Reused site %(site_id)s", {"site_id": site.id})
        return site

    def restore_site_from_backup(
        self,
        backup_path: Path,
        name: str,
        reuse: bool = False,
        check: bool = True,
    ) -> Site:
        """Restore a site from a backup.

        Args:
            check:  Fail if `omd restore` could not finalize the restored site. Pass False to
                    handle that yourself: the site is then returned *stopped*, with an outdated
                    core configuration and a closed livestatus port. Inside a k8s pod
                    (POD_LABEL set) its TMPFS is switched off, as for created sites.
        """
        self._base_ident = ""
        site = self._site_obj(name)

        if not reuse and site.exists():
            raise RuntimeError(
                f"Site {name} already existing. Please remove it before restoring it from a backup."
            )

        try:
            site.install_cmk()
        except FileNotFoundError:
            pytest.skip(
                f"Base-version '{site.version.version}' is not available for distro "
                f"{os.environ.get('DISTRO')}"
            )
        logger.info("Creating %(name)s site from backup...", {"name": name})

        omd_restore_cmd = (
            ["sudo", "omd", "restore", "--apache-reload"]
            + (["--reuse", "--kill"] if reuse else [])
            + [backup_path]
        )

        completed_process = subprocess.run(
            omd_restore_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            check=False,
        )

        if completed_process.returncode != 0:
            if check:
                raise RuntimeError(
                    f"Restoring site from backup failed!\n{completed_process.stdout.strip()}"
                )
            logger.warning(
                "'omd restore' could not finalize site '%(name)s'. Returning it stopped:\n"
                "%(output)s",
                {"name": name, "output": completed_process.stdout.strip()},
            )
            # 'omd restore' aborted before it could register the site with the system apache.
            # Without that, the site is not reachable via HTTP once it is started.
            _ = run(["omd", "update-apache-config", name], sudo=True)
            restart_httpd()
            site = self.get_existing_site(site.id, start=False)
            site.disable_tmpfs_on_k8s()
            return site

        site = self.get_existing_site(site.id, start=False)
        site.disable_tmpfs_on_k8s()
        site.start()
        restart_httpd()

        return site

    @staticmethod
    def backup_site(site_id: str, backup_path: Path, no_past: bool = False) -> None:
        """Generate a backup of the given site and save it to the given path.

        Args:
            site_id: ID of the site to back up.
            backup_path: Full path (including filename) where the save the backup.
            no_past: If True, the backup will be created with the '--no-past' flag.
        """
        logger.info(
            "Creating backup of site '%(site_id)s' to '%(backup_path)s'...",
            {"site_id": site_id, "backup_path": backup_path},
        )
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "omd",
            "backup",
            *(["--no-past"] if no_past else []),
            site_id,
            str(backup_path),
        ]
        run(
            cmd,
            check=True,
            sudo=True,
        )
        logger.info(
            "Backup of site '%(site_id)s' created at '%(backup_path)s'.",
            {"site_id": site_id, "backup_path": backup_path},
        )

    @contextmanager
    def copy_site(self, site: Site, copy_name: str) -> Iterator[Site]:
        site_copy = self._site_obj(copy_name)

        if site_copy.exists():
            raise RuntimeError(
                f"Site '{copy_name}' already existing. Please remove it before performing a copy."
            )

        site.stop()
        logger.info(
            "Copying site '%(src_site_id)s' to site '%(dst_site_id)s'...",
            {"src_site_id": site.id, "dst_site_id": site_copy.id},
        )
        run(["omd", "cp", site.id, site_copy.id], sudo=True)
        site_copy = self.get_existing_site(copy_name)
        site_copy.start()

        site.start()

        try:
            yield site_copy

        finally:
            if is_cleanup_enabled():
                logger.info("Removing site '%(site_id)s'...", {"site_id": site_copy.id})
                site_copy.rm()

    @contextmanager
    def renamed_site(self, site: Site, new_name: str) -> Iterator[Site]:
        """Rename the site with `omd mv`, and give it its old name back afterwards.

        With its old name back, the site is stopped and removed like any other.
        """
        renamed = self._site_obj(new_name)
        if renamed.exists():
            raise RuntimeError(f"Site '{renamed.id}' already exists, cannot rename a site to it.")

        self._rename(site, renamed.id)
        try:
            renamed = self.get_existing_site(new_name)
            yield renamed

        finally:
            self._rename(renamed, site.id)
            site.start()

    @staticmethod
    def _rename(site: Site, new_site_id: str) -> None:
        site.stop()
        logger.info(
            "Renaming site '%(site_id)s' to '%(new_site_id)s'...",
            {"site_id": site.id, "new_site_id": new_site_id},
        )
        run(["omd", "mv", site.id, new_site_id], sudo=True)

    def interactive_update(
        self,
        test_site: Site,
        target_package: CMKPackageInfo,
        min_version: CMKVersion,
        conflict_mode: str = "keepold",
        logfile_path: str = "/tmp/sep.out",
        timeout: int = 60,
        abort: bool = False,
        failed_precheck: bool = False,
        disable_extensions: bool = False,
        n_extensions: int = 0,
        skip_if_version_not_supported: bool = True,
        license_ca_certificate: Certificate | None = None,
    ) -> Site:
        """Update the test-site with the given target-package, if supported.

        Such update process is performed interactively via Pexpect.

        Args:
            test_site:          The cmk site to be updated.
            target_package:     The target cmk package to update to.
            min_version:        The minimum cmk version supported for the update.
            conflict_mode:      The conflict mode for the update.
            logfile_path:       The path to the logfile.
            timeout:            The timeout for the expected dialog to appear during the update
                                process.
            abort:              If True, the abort dialog is expected to appear and the update
                                process will be aborted.
            failed_precheck:    If True, the precheck steps are expected to fail and the update
                                process will be aborted.
            disable_extensions: If True, installed cmk extensions (MKPs) will be disabled if the
                                corresponding dialog appears during the update process.
            n_extensions:       The expected number of extensions to be disabled during the update
                                process.
            skip_if_version_not_supported:
                                If True, the test will be skipped if the base version is not
                                supported for the update to the target version.
            license_ca_certificate:
                                The CA certificate to use for licensing: it will be replaced in the
                                target package during the update process so that the site can use
                                the mocked CA certificate for license validation.

        Returns:
            Site:              The updated site object.
        """
        base_package: CMKPackageInfo = test_site.package
        self._package = target_package

        # refresh site object to install the correct target version
        self._base_ident = ""
        site = self.get_existing_site(test_site.id, init_livestatus=False)

        site.install_cmk()
        site.stop()

        logger.info(
            "Updating '%(site_id)s' site from '%(base_version)s' version to "
            "'%(target_version)s' version...",
            {
                "site_id": site.id,
                "base_version": base_package.omd_version(),
                "target_version": target_package.omd_version(),
            },
        )

        pexpect_dialogs = []
        version_supported = base_package.version >= min_version
        if not version_supported and not skip_if_version_not_supported:
            pytest.fail(
                "Trying to update to an unsupported version.\n"
                f"Minimum supported version: {min_version}\n"
                f"Base version: {base_package.version}\n"
            )
        if version_supported:
            logger.info("Updating to a supported version.")
            pexpect_dialogs.extend(
                [
                    PExpectDialog(
                        expect=(
                            f"You are going to update the site {site.id} "
                            f"from version {base_package.omd_version()} "
                            f"to version {target_package.omd_version()}."
                        ),
                        send="u\r",
                    )
                ]
            )
        else:  # update-process not supported. Still, verify the correct message is displayed
            logger.info(
                "Updating '%(site_id)s' site from version '%(base_version)s' to "
                "version '%(target_version)s' is not supported",
                {
                    "site_id": site.id,
                    "base_version": base_package.omd_version(),
                    "target_version": target_package.omd_version(),
                },
            )

            pexpect_dialogs.extend(
                [
                    PExpectDialog(
                        expect=(
                            f"ERROR: You are trying to update from "
                            f"{base_package.omd_version()} to "
                            f"{target_package.omd_version()} which is not supported."
                        ),
                        send="\r",
                    )
                ]
            )

        pexpect_dialogs.extend(
            [PExpectDialog(expect="Wrong permission", send="d", count=0, optional=True)]
        )

        if abort:
            pexpect_dialogs.extend([PExpectDialog(expect="Abort the update process?", send="A\r")])

        if disable_extensions:
            pexpect_dialogs.extend(
                [
                    PExpectDialog(
                        expect="disable the extension package",
                        send="d\r",
                        count=n_extensions,
                        optional=True,
                    )
                ]
            )

        # A dialog behind the abort would end on EOF and report the exit code of the abort.
        if conflict_mode == "ask" and not abort:
            pexpect_dialogs.extend(
                [
                    PExpectDialog(
                        # Only an update from a version before 3.0 asks this.
                        expect="switch to the single-directory layout now",
                        send="no\r",
                        optional=True,
                    )
                ]
            )

        with (
            replace_package_ca_certificate(
                package_root=Path(target_package.version_path()),
                ca_cert=license_ca_certificate,
            )
            if license_ca_certificate is not None
            else nullcontext()
        ):
            rc = spawn_expect_process(
                [
                    "/usr/bin/sudo",
                    "omd",
                    "-V",
                    target_package.version_directory(),
                    "update",
                    f"--conflict={conflict_mode}",
                    site.id,
                ],
                dialogs=pexpect_dialogs,
                logfile_path=logfile_path,
                timeout=timeout,
            )

        if abort:
            if rc != 0:
                raise AssertionError(
                    f"Update process with aborted scenario failed.\n"
                    "Logfile content:\n"
                    f"{pprint.pformat(Path(logfile_path).read_text(), indent=4)}\n\n"
                )

            site.start()
            return site
        if failed_precheck:
            if rc != 256:
                raise AssertionError(
                    f"Update process with failed precheck scenario did not fail as expected.\n"
                    "Logfile content:\n"
                    f"{pprint.pformat(Path(logfile_path).read_text(), indent=4)}\n\n"
                )
            return site
        if version_supported:
            if rc != 0:
                raise AssertionError(
                    f"Failed to interactively update the test-site!\n"
                    "Logfile content:\n"
                    f"{pprint.pformat(Path(logfile_path).read_text(), indent=4)}\n\n"
                    f"You might want to consider modifying {min_version=} to adapt it to the "
                    "current minimal supported version."
                )
        else:
            if rc != 256:
                raise AssertionError(f"Executed command returned {rc} exit status. Expected: 256")
            pytest.skip(f"{base_package} is not a supported version for {target_package}")

        with open(logfile_path) as logfile:
            logger.debug("OMD automation logfile: %(logfile)s", {"logfile": logfile.read()})

        test_site.package = target_package
        # refresh the site object after creating the site
        site = self.get_existing_site(test_site.id)

        if site.version.version != target_package.version.version:
            raise AssertionError(
                "Version mismatch after update process:\n"
                f"Expected version: {target_package.version.version}\n"
                f"Actual version: {site.version.version}"
            )

        _assert_tmpfs(site, base_package.version)
        if not site.edition.is_cloud_edition():
            _assert_nagvis_server(target_package)

        # start the site after manually installing it
        site.start()

        if not site.is_running():
            raise RuntimeError("Site is not running!")
        logger.info("Site %(site_id)s is up", {"site_id": site.id})

        restart_httpd()

        return site

    def update_as_site_user(
        self,
        test_site: Site,
        target_package: CMKPackageInfo = CMKPackageInfo(
            version_from_env(
                fallback_version_spec=CMKVersion.DAILY,
                fallback_branch=current_branch_name(),
            ),
            edition=edition_from_env(),
        ),
        min_version: CMKVersion = get_min_version(),
        conflict_mode: str = "keepold",
        start_site_after_update: bool = True,
        skip_if_version_not_supported: bool = True,
        license_ca_certificate: Certificate | None = None,
    ) -> Site:
        """
        Update the test-site with the given target-package.
        Such update process is performed as the site user.

        Args:
            license_ca_certificate:
                                The CA certificate to use for licensing: it will be replaced in the
                                target package during the update process so that the site can use
                                the mocked CA certificate for license validation.
        """
        base_package = test_site.package
        self._package = target_package

        version_supported = base_package.version >= min_version
        if not version_supported:
            if skip_if_version_not_supported:
                pytest.skip(
                    f"{base_package.version} is not a supported version for {target_package.version}"
                )
            else:
                pytest.fail(
                    "Trying to update to an unsupported version.\n"
                    f"Minimum supported version: {min_version}\n"
                    f"Base version: {base_package.version}\n"
                )

        # refresh site object to install the correct target version
        self._base_ident = ""
        site = self.get_existing_site(test_site.id, init_livestatus=False)

        site.install_cmk()
        site.stop()

        logger.info(
            "Updating %(site_id)s site from %(base_version)s to %(target_version)s ...",
            {
                "site_id": site.id,
                "base_version": base_package.omd_version(),
                "target_version": target_package.omd_version(),
            },
        )

        cmd = [
            "omd",
            "-V",
            target_package.version_directory(),
            "update",
            "--confirm-version",
            "--confirm-edition",
            "--confirm-requires-root",
            f"--conflict={conflict_mode}",
        ]

        with (
            replace_package_ca_certificate(
                package_root=Path(target_package.version_path()),
                ca_cert=license_ca_certificate,
            )
            if license_ca_certificate is not None
            else nullcontext()
        ):
            _ = site.run(cmd)

        test_site.package = target_package
        # refresh the site object after creating the site
        site = self.get_existing_site(site.id)

        if site.version.version != target_package.version.version:
            raise AssertionError(
                "Version mismatch after update process:\n"
                f"Expected version: {target_package.version.version}\n"
                f"Actual version: {site.version.version}"
            )

        _assert_tmpfs(site, base_package.version)
        if not site.edition.is_cloud_edition():
            _assert_nagvis_server(target_package)

        if start_site_after_update:
            # start the site after manually installing it
            site.start()

            if not site.is_running():
                raise RuntimeError("Site is not running!")
            logger.info("Site %(site_id)s is up", {"site_id": site.id})

            restart_httpd()
            site.openapi.changes.activate_and_wait_for_completion()

        return site

    @contextmanager
    def get_test_site_ctx(
        self,
        name: str = "central",
        description: str = "",
        auto_cleanup: bool = True,
        auto_restart_httpd: bool = False,
        init_livestatus: bool = True,
        save_results: bool = True,
        report_crashes: bool = True,
        tracing_config: TracingConfig = NO_TRACING,
        global_settings_updates: Iterable[GlobalSettingsUpdate] = (),
        lifecycle_wrapper: Callable[[Site], AbstractContextManager[object]] | None = None,
    ) -> Iterator[Site]:
        yield from self.get_test_site(
            name=name,
            description=description,
            auto_cleanup=auto_cleanup,
            auto_restart_httpd=auto_restart_httpd,
            init_livestatus=init_livestatus,
            save_results=save_results,
            report_crashes=report_crashes,
            tracing_config=tracing_config,
            global_settings_updates=global_settings_updates,
            lifecycle_wrapper=lifecycle_wrapper,
        )

    def get_test_site(
        self,
        name: str = "central",
        description: str = "",
        auto_cleanup: bool = True,
        auto_restart_httpd: bool = False,
        init_livestatus: bool = True,
        save_results: bool = True,
        report_crashes: bool = True,
        tracing_config: TracingConfig = NO_TRACING,
        global_settings_updates: Iterable[GlobalSettingsUpdate] = (),
        lifecycle_wrapper: Callable[[Site], AbstractContextManager[object]] | None = None,
    ) -> Iterator[Site]:
        """Return a fully set-up test site (for use in site fixtures).

        With SITE_ID (--site-id) set, the existing site of that name is used instead of `name`:
        it is started if stopped, prepared for tests and not deleted afterwards. Any further
        site request gets the same site and logs a warning.

        Raises:
            NotImplementedError: SITE_ID is set for the Cloud edition, which it does not support.
            RuntimeError: SITE_ID names a site that does not exist.
        """
        name_ = (site_id_override := os.environ.get(ENV_VAR_SITE_ID)) or name
        if site_id_override and self.edition.is_cloud_edition():
            raise NotImplementedError(
                f"{ARG_SITE_ID} / {ENV_VAR_SITE_ID} does not support the Cloud edition"
            )
        reuse_site = bool(site_id_override) or os.environ.get(ENV_VAR_REUSE, "0") == "1"
        no_cleanup = os.environ.get(ENV_VAR_CLEANUP) == "0"
        # A site will not be deleted when either SITE_ID is set, REUSE=1 or CLEANUP=0
        delete_site = not (reuse_site or no_cleanup)

        if site_id_override and (site_id_obj := SiteFactory._site_id_obj) is not None:
            logger.warning(
                "%(arg_site_id)s: creation of test-specific site %(name)r overridden! "
                "Using %(site_id)r instead.",
                {"arg_site_id": ARG_SITE_ID, "name": name, "site_id": site_id_obj.id},
            )
            try:
                yield site_id_obj
            finally:
                self._teardown_test_site(
                    site_id_obj,
                    save_results=save_results,
                    report_crashes=report_crashes,
                    delete_site=auto_cleanup and delete_site,
                )
            return

        site = self.get_existing_site(name_, use_name_only=bool(site_id_override), start=reuse_site)
        if site.exists():
            if reuse_site:
                log_msg = ARG_SITE_ID if site_id_override else ARG_REUSE
                logger.info(
                    'Using pre-existing site "%(site_id)s" (%(reason)s)',
                    {"site_id": site.id, "reason": log_msg},
                )
                if site.version != self.version:
                    # issue a warning if the version and/or edition differ
                    # we will still continue, as the tester/user might have a good reason for this
                    logger.warning(
                        "%s was set, but versions and/or editions differ. May cause issues.",
                        log_msg,
                    )
                    logger.warning("  existing : version=%(version)s.", {"version": site.version})
                    logger.warning("  requested: version=%(version)s.", {"version": self.version})
            else:
                logger.info(
                    'Dropping existing site "%(site_id)s" (%(env_var)s=0)',
                    {"site_id": site.id, "env_var": ENV_VAR_REUSE},
                )
                site.rm()
        elif site_id_override:
            raise RuntimeError(f"{ARG_SITE_ID}: no OMD site named {site_id_override!r} exists.")
        if not site.exists():
            site = self.get_site(name_, use_name_only=bool(site_id_override))

        try:
            for global_settings_update in global_settings_updates:
                site.update_global_settings(
                    global_settings_update.relative_path,
                    global_settings_update.update,
                )
            wrapper: AbstractContextManager[object] = (
                lifecycle_wrapper(site) if lifecycle_wrapper is not None else nullcontext()
            )
            with wrapper:
                self.initialize_site(
                    site,
                    init_livestatus=init_livestatus,
                    prepare_for_tests=True,
                    tracing_config=tracing_config,
                    auto_restart_httpd=auto_restart_httpd,
                )
                if site_id_override:
                    SiteFactory._site_id_obj = site
                logger.info(
                    'Site "%(site_id)s" is ready!%(description)s',
                    {
                        "site_id": site.id,
                        "description": f" [{description}]" if description else "",
                    },
                )
                yield site
        finally:
            self._teardown_test_site(
                site,
                save_results=save_results,
                report_crashes=report_crashes,
                delete_site=auto_cleanup and delete_site,
            )

    def _teardown_test_site(
        self, site: Site, *, save_results: bool, report_crashes: bool, delete_site: bool
    ) -> None:
        if save_results:
            site.save_results()
        if report_crashes:
            site.report_crashes(ignore_bakery_crashes=self._ignore_bakery_crashes)
        if delete_site:
            logger.info(
                'Dropping site "%(site_id)s" (set %(env_var)s=0 to keep it)',
                {"site_id": site.id, "env_var": ENV_VAR_CLEANUP},
            )
            site.stop()
            site.rm()
        else:
            logger.info('Keeping site "%(site_id)s"', {"site_id": site.id})

    @contextmanager
    def connected_remote_site(
        self,
        site_name: str,
        central_site: Site,
        site_description: str = "",
        enable_replication: bool | None = None,
        disable_remote_configuration: bool = True,
        lifecycle_wrapper: Callable[[Site], AbstractContextManager[object]] | None = None,
    ) -> Iterator[Site]:
        """Use a dynamically created, connected a remote site.

        Clean up site and connection during teardown.

        Args:
            site_name: The name of the remote site to be created.
            central_site: The central site to connect the new remote site to.
            site_description: The description text for the remote site.
            enable_replication: Specifies if replication will be enabled or not.
                By default, replication will be enabled for sites with matching editions.
            disable_remote_configuration: Disables WATO on the remote site when True (default).
                Set to False to keep WATO enabled on the remote site while it is still recognised
                as a distributed-setup remote (is_distributed_setup_remote_site = True).
            lifecycle_wrapper: Optional context manager factory for edition-specific
                site environment setup (e.g. ``edition_setup(edition).site_environment``).

        Yields:
            Site object for the connected remote site.

        Raises:
            NotImplementedError: A SITE_ID (--site-id) site is in use; distributed setups are
                not supported with it.
        """
        if SiteFactory._site_id_obj is not None:
            raise NotImplementedError(
                f"{ARG_SITE_ID} / {ENV_VAR_SITE_ID} does not support distributed setups"
            )

        with (
            self.get_test_site_ctx(
                site_name,
                description=site_description,
                auto_restart_httpd=True,
                tracing_config=tracing_config_from_env(os.environ),
                lifecycle_wrapper=lifecycle_wrapper,
            ) as remote_site,
            remote_connection(
                central_site=central_site,
                remote_site=remote_site,
                enable_replication=enable_replication,
                disable_remote_configuration=disable_remote_configuration,
            ),
        ):
            yield remote_site

    def remove_site(self, name: str) -> None:
        if f"{self._base_ident}{name}" in self._sites:
            site_id = f"{self._base_ident}{name}"
        elif name in self._sites:
            site_id = name
        else:
            logger.debug("Found no site for name %(name)s.", {"name": name})
            return
        logger.info("Removing site %(site_id)s", {"site_id": site_id})
        self._sites[site_id].rm()
        del self._sites[site_id]

    def _get_ident(self) -> str:
        new_ident = self._base_ident + str(self._index)
        self._index += 1
        return new_ident

    def _site_obj(self, name: str, use_name_only: bool = False) -> Site:
        _complete_name = name if use_name_only else f"{self._base_ident}{name}"
        if _complete_name in self._sites:
            return self._sites[_complete_name]
        # For convenience, allow to retrieve site by name or full ident
        if name in self._sites:
            return self._sites[name]

        return Site(
            package=self._package,
            site_id=_complete_name,
            reuse=False,
            enforce_english_gui=self._enforce_english_gui,
        )

    def save_results(self) -> None:
        logger.info("Saving results")
        for _site_id, site in sorted(self._sites.items(), key=lambda x: x[0]):
            logger.info("Saving results of site %(site_id)s", {"site_id": site.id})
            site.save_results()

    def report_crashes(self, ignore_bakery_crashes: bool = False) -> None:
        logger.info("Reporting crashes")
        for _site_id, site in sorted(self._sites.items(), key=lambda x: x[0]):
            logger.info("Reporting crashes of site %(site_id)s", {"site_id": site.id})
            site.report_crashes(ignore_bakery_crashes=ignore_bakery_crashes)

    def cleanup(self) -> None:
        logger.info("Removing sites")
        for site_id in list(self._sites.keys()):
            self.remove_site(site_id)


def get_site_factory(
    *,
    prefix: str,
    package: CMKPackageInfo | None = None,
    fallback_branch: str | Callable[[], str] | None = None,
    ignore_bakery_crashes: bool = False,
) -> SiteFactory:
    """retrieves a correctly parameterized SiteFactory object

    This will be either
        * the default one (daily) or
        * as parameterized from the environment
    """
    package_info = package or CMKPackageInfo(
        version_from_env(
            fallback_version_spec=CMKVersion.DAILY,
            fallback_branch=fallback_branch,
        ),
        edition_from_env(),
    )
    logger.info(
        "Version: %(version)s, Edition: %(edition)s, Branch: %(branch)s",
        {
            "version": package_info.version.version,
            "edition": package_info.edition.long,
            "branch": package_info.version.branch,
        },
    )
    return SiteFactory(
        package=package_info,
        prefix=prefix,
        ignore_bakery_crashes=ignore_bakery_crashes,
    )


class PythonHelper:
    """Execute a python helper script executed in the site context

    Several tests need to execute some python code in the context
    of the Checkmk site under test. This object helps to copy
    and execute the script."""

    def __init__(self, site: Site, helper_path: Path) -> None:
        self.site: Final = site
        self.helper_path: Final = helper_path
        self.site_path: Final = site.root / self.helper_path.name

    @contextmanager
    def copy_helper(self) -> Iterator[None]:
        self.site.write_file(
            str(self.site_path.relative_to(self.site.root)),
            self.helper_path.read_text(),
        )
        try:
            yield
        finally:
            self.site.delete_file(str(self.site_path))

    @overload
    def check_output(
        self,
        input_: str | None = None,
        encoding: str = "utf-8",
        args: list[str] | None = None,
    ) -> str: ...

    @overload
    def check_output(
        self,
        input_: str | None = None,
        encoding: None = ...,
        args: list[str] | None = None,
    ) -> bytes: ...

    def check_output(
        self,
        input_: str | None = None,
        encoding: str | None = "utf-8",
        args: list[str] | None = None,
    ) -> str | bytes:
        with self.copy_helper():
            return self.site.check_output(
                ["python3", str(self.site_path)] + (args or []),
                input_=input_,
                encoding=encoding,
                stderr=subprocess.PIPE,
            )

    @overload
    def run(
        self,
        input_: str | None = None,
        encoding: str = "utf-8",
        args: list[str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]: ...

    @overload
    def run(
        self,
        input_: str | None = None,
        encoding: None = ...,
        args: list[str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]: ...

    def run(
        self,
        input_: str | None = None,
        encoding: str | None = "utf-8",
        args: list[str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes]:
        with self.copy_helper():
            return self.site.run(
                ["python3", str(self.site_path)] + (args or []),
                input_=input_,
                encoding=encoding,
                capture_output=True,
                check=check,
            )

    @contextmanager
    def execute(  # type: ignore[misc]
        self,
        preserve_env: list[str] | None = None,
        args: list[str] | None = None,
        **kwargs: Any,
    ) -> Iterator[subprocess.Popen[str]]:
        with self.copy_helper():
            yield self.site.execute(
                ["python3", str(self.site_path)] + (args or []), preserve_env, **kwargs
            )


def _assert_tmpfs(site: Site, from_version: CMKVersion) -> None:
    # restoring the tmpfs was broken and has been fixed with
    # 3448a7da56ed6d4fa2c2f425d0b1f4b6e02230aa
    if (
        (CMKVersion("2.1.0p36") <= from_version < CMKVersion("2.2.0"))
        or (CMKVersion("2.2.0p13") <= from_version < CMKVersion("2.3.0"))
        or CMKVersion("2.3.0b1") <= from_version
    ):
        # tmpfs should have been restored:
        tmp_dirs = site.listdir("tmp/check_mk")
        if missing := {"counters", "piggyback", "piggyback_sources"} - set(tmp_dirs):
            raise AssertionError(f"tmpfs was not restored, missing in tmp/check_mk: {missing}")


def _assert_nagvis_server(package: CMKPackageInfo) -> None:
    nagvis_server_path = Path(
        f"/opt/omd/versions/{str(package)}/share/nagvis/htdocs/server/core/classes"
    )
    if not nagvis_server_path.exists():
        raise AssertionError(f"NagVis server classes missing: {nagvis_server_path}")


def tracing_config_from_env(env: Mapping[str, str]) -> TracingConfig:
    return TracingConfig(
        collect_traces=(
            env.get("OTEL_SDK_DISABLED") != "true" and bool(env.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
        ),
        otlp_endpoint=env.get("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
        extra_resource_attributes=_resource_attributes_from_env(env),
    )


def _resource_attributes_from_env(env: Mapping[str, str]) -> Mapping[str, str]:
    """Extract tracing resource attributes from the process environment

    This is meant to transport information exposed by the CI to tracing context in case the
    information is available. In case it is not there, be silent and don't expose the missing
    attribute.
    """
    return {
        name: val
        for name, val in [
            ("cmk.version.version", env.get(ENV_VAR_VERSION)),
            ("cmk.version.edition_short", env.get(ENV_VAR_EDITION)),
            ("cmk.version.branch", env.get("BRANCH")),
            ("cmk.version.distro", env.get("DISTRO")),
            ("cmk.ci.node_name", env.get("CI_NODE_NAME")),
            ("cmk.ci.workspace", env.get("CI_WORKSPACE")),
            ("cmk.ci.job_name", env.get("CI_JOB_NAME")),
            ("cmk.ci.build_number", env.get("CI_BUILD_NUMBER")),
            ("cmk.ci.build_url", env.get("CI_BUILD_URL")),
        ]
        if val
    }


@contextmanager
def remote_connection(
    *,
    central_site: Site,
    remote_site: Site,
    enable_replication: bool | None = None,
    disable_remote_configuration: bool = True,
) -> Iterator[None]:
    """Set up the site connection between central and remote site for a distributed setup

    Args:
        central_site: The central site of the distributed setup.
        remote_site: The remote site to connect to.
        enable_replication: Specifies if replication will be enabled or not.
            By default, replication will be enabled for sites with matching editions.
        disable_remote_configuration: Disables WATO on the remote site when True (default).
            Set to False to keep WATO enabled on the remote site while it is still recognised
            as a distributed-setup remote (is_distributed_setup_remote_site = True).
    """
    basic_settings = {
        "alias": f"Remote site {remote_site.id}",
        "site_id": remote_site.id,
    }
    if central_site.edition.is_ultimatemt_edition():
        basic_settings["customer"] = "provider"
    if enable_replication is None:
        enable_replication = central_site.edition == remote_site.edition
    if enable_replication:
        configuration_connection = {
            "enable_replication": True,
            "url_of_remote_site": remote_site.internal_url,
            "disable_remote_configuration": disable_remote_configuration,
            "ignore_tls_errors": True,
            "direct_login_to_web_gui_allowed": True,
            "user_sync": {"sync_with_ldap_connections": "all"},
            "replicate_event_console": True,
            "replicate_extensions": True,
            "is_trusted": False,
        }
        # stay backwards-compatible for adding older remote sites:
        # only set message_broker_port for CMK2.4.0+
        if remote_site.version >= CMKVersion("2.4.0"):
            configuration_connection["message_broker_port"] = remote_site.message_broker_port
        # the site management endpoint only knows authentication_connections since CMK3.0.0
        if CMKVersion(central_site.version.semantic) >= CMKVersion("3.0.0"):
            configuration_connection["authentication_connections"] = {
                "type": "all",
                "connection_types": ["ldap", "saml"],
            }
    else:
        configuration_connection = {
            "enable_replication": False,
        }
    site_config: dict[str, object] = {
        "basic_settings": basic_settings,
        "status_connection": {
            "connection": {
                "socket_type": "tcp",
                "host": remote_site.http_address,
                "port": remote_site.livestatus_port,
                "encrypted": False,
                "verify": False,
            },
            "proxy": {
                "use_livestatus_daemon": "direct",
            },
            "connect_timeout": 2,
            "persistent_connection": False,
            "url_prefix": f"/{remote_site.id}/",
            "status_host": {"status_host_set": "disabled"},
            "disable_in_status_gui": False,
        },
        "configuration_connection": configuration_connection,
    }
    logger.info(
        "Create site connection from '%(central_site_id)s' to '%(remote_site_id)s'",
        {"central_site_id": central_site.id, "remote_site_id": remote_site.id},
    )
    connection_created = False
    try:
        central_site.openapi.sites.create(site_config)
        # the connection exists now and has to be removed again, even if the
        # login or the activation below fails
        connection_created = True
        if configuration_connection.get("enable_replication"):
            # CMK-27517: login won't work when replication is disabled
            # CMK-27518: login won't work for the community edition (even if site URL is set via UI)
            logger.info(
                "Establish site login '%(central_site_id)s' to '%(remote_site_id)s'",
                {"central_site_id": central_site.id, "remote_site_id": remote_site.id},
            )
            central_site.openapi.sites.login(remote_site.id)
        logger.info("Activating site setup changes")
        central_site.openapi.changes.activate_and_wait_for_completion(
            # this seems to be necessary to avoid sporadic CI failures
            force_foreign_changes=True,
        )
        logger.info(
            "Connection from '%(central_site_id)s' to '%(remote_site_id)s' established",
            {"central_site_id": central_site.id, "remote_site_id": remote_site.id},
        )
        yield
    finally:
        if connection_created and is_cleanup_enabled():
            logger.info(
                "Remove site connection from '%(central_site_id)s' to '%(remote_site_id)s'",
                {"central_site_id": central_site.id, "remote_site_id": remote_site.id},
            )
            logger.info(
                "Hosts left: %(hosts)s", {"hosts": central_site.openapi.hosts.get_all_names()}
            )
            logger.info(
                "Delete remote site connection '%(remote_site_id)s'",
                {"remote_site_id": remote_site.id},
            )
            central_site.openapi.sites.delete(remote_site.id)
            logger.info("Activating site removal changes")
            central_site.openapi.changes.activate_and_wait_for_completion(
                # this seems to be necessary to avoid sporadic CI failures
                force_foreign_changes=True,
            )


@contextmanager
def replace_package_ca_certificate(package_root: Path, ca_cert: Certificate) -> Iterator[None]:
    """Replace the license CA certificate in the given package."""
    ca_cert_file = (
        package_root / "share" / "check_mk" / "licensing" / "ca-certificate.pem"
    ).resolve()
    ca_cert_backup = ca_cert_file.parent / f"{ca_cert_file.name}.bak"
    ca_cert_file_exists = (
        run(["test", "-e", ca_cert_file.as_posix()], sudo=True, check=False).returncode == 0
    )
    ca_cert_backup_exists = (
        run(["test", "-e", ca_cert_backup.as_posix()], sudo=True, check=False).returncode == 0
    )
    backup_and_restore = ca_cert_file_exists and not ca_cert_backup_exists
    if backup_and_restore:
        run(["cp", ca_cert_file.as_posix(), ca_cert_backup.as_posix()], check=False, sudo=True)
    try:
        write_file(ca_cert_file, ca_cert.dump_pem().bytes, sudo=True)
        yield
    finally:
        if backup_and_restore:
            run(["mv", ca_cert_backup.as_posix(), ca_cert_file.as_posix()], sudo=True)
