#!/usr/bin/env python3
# Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"
# mypy: disable-error-code="no-untyped-call"
# mypy: disable-error-code="type-arg"

"""agent_redfish

Checkmk special agent for monitoring Redfish management interfaces.
"""

import argparse
import contextlib
import json
import logging
import sys
import time
from collections.abc import Collection, Container, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any, Final, Literal, Self

import urllib3
from redfish.rest.v1 import (
    HttpClient,
    InvalidCredentialsError,
    JsonDecodingError,
    redfish_client,
    RestResponse,
    RetriesExhaustedError,
    ServerDownOrUnreachableError,
    SessionCreationError,
)

from cmk.password_store.v1 import (
    Obfuscator,
    parser_add_secret_option,
    resolve_secret_option,
    Secret,
)
from cmk.plugins.redfish.lib import detect_vendor, REDFISH_SECTIONS, Vendor
from cmk.server_side_programs.v1 import (
    ObfuscatedStorage,
    report_agent_crashes,
    Storage,
    vcrtrace,
)

LOGGER = logging.getLogger(__name__)

__version__ = "3.0.0-beta.1"

AGENT = "redfish"

PASSWORD_OPTION = "password"

# (registry, key) of a MessageId, matched regardless of its version
_RETRY_LATER_MESSAGES: Final = frozenset(
    {
        ("Base", "ServiceTemporarilyUnavailable"),
        ("iLO", "ResourceNotReadyRetry"),
        ("HpeCommon", "ResourceNotReadyRetry"),
    }
)
# How long Checkmk may serve a section's last good copy while the device keeps answering
# it as temporarily unavailable. Our own bound: neither Redfish nor Checkmk defines one.
_MAX_STALE_AGE: Final = 300
# sections fetched from the links in another section's entries
_DEPENDENT_SECTIONS: Final[Mapping[str, Sequence[str]]] = {
    "Storage": ("Drives", "Volumes"),
    "SmartStorage": ("ArrayControllers", "HostBusAdapters"),
    "ArrayControllers": ("LogicalDrives", "PhysicalDrives"),
    "PowerSubsystem": ("PowerSupplies",),
}


class CannotRecover(RuntimeError):
    pass


class TemporarilyUnavailable(CannotRecover):
    """The device asked us to retry the request later"""


def _make_section_header(
    name: str,
    separator: str | None,
    cachetime: int | None,
    validity: int | None,
    persist_until: int | None = None,
) -> str:
    sepstr = f":sep({ord(separator)})" if separator else ""
    # Note: we assume that we always have both cachetime and validity or none.
    # Refactor to ensure this architecturally.
    cachestr = f":cached({cachetime},{validity})" if cachetime and validity else ""
    persiststr = f":persist({persist_until})" if persist_until else ""
    return f"<<<{name}{sepstr}{cachestr}{persiststr}>>>"


class ClientSession:
    """Client session data"""

    def __init__(self, location: str, session: str) -> None:
        self.location: Final = location
        self.session: Final = session

    @classmethod
    def loadf(cls, secrets: ObfuscatedStorage[Secret[str]]) -> Self | None:
        """Load session data from file"""
        if (raw := secrets.read("session", None)) is None:
            return None
        try:
            raw_json = json.loads(raw.reveal())
        except json.JSONDecodeError:
            return None
        return cls(location=str(raw_json["location"]), session=str(raw_json["session"]))

    def savef(self, secrets: ObfuscatedStorage[Secret[str]]) -> None:
        """Save session data to file"""
        secrets.write(
            "session", Secret(json.dumps({"location": self.location, "session": self.session}))
        )


class RedfishClient:
    """the redfish.HttpClient is completely untyped, so wrap it"""

    def __init__(self, client: HttpClient) -> None:
        self._client = client

    def get(self, url: str, timeout: int | None) -> RestResponse:
        try:
            return self._client.get(url, timeout=timeout)
        except RetriesExhaustedError as excp:
            raise CannotRecover("ERROR: too many retries for connection attempt") from excp

    def make_session(
        self, secrets: ObfuscatedStorage[Secret[str]], auth: Literal["session"]
    ) -> None:
        if session := ClientSession.loadf(secrets):
            self._client.set_session_location(session.location)
            self._client.set_session_key(session.session)
            if (
                self._client.get("/redfish/v1/SessionService/Sessions", None).status
                == HTTPStatus.OK
                or self._client.get("/redfish/v1/Sessions", None).status == HTTPStatus.OK
            ):
                return
            # cleanup old session information
            self._client.set_session_location(None)
            self._client.set_session_key(None)

        # Login with the Redfish client
        self._client.login(auth=auth)
        ClientSession(
            str(self._client.get_session_location()), str(self._client.get_session_key())
        ).savef(secrets)


@dataclass
class RedfishData:
    """Redfish data object"""

    hostname: str
    use_cache: bool
    redfish_connection: RedfishClient
    debug: bool = False
    sections: set[str] = field(default_factory=set)
    cache_per_section: Mapping[str, int] = field(default_factory=dict)
    cache_timestamp_per_section: Mapping[str, int] = field(default_factory=dict)
    manager_data: Mapping[str, object] | None = None
    chassis_data: Mapping[str, object] | None = None
    base_data: Mapping[str, Any] = field(default_factory=dict)
    vendor_data: Vendor | None = None
    section_data: dict[str, Any] = field(default_factory=dict)
    emitted_sections: set[str] = field(default_factory=set)
    left_out_sections: set[str] = field(default_factory=set)
    # sections that an entry which could not be fetched might have supplied data to
    incomplete_sections: set[str] = field(default_factory=set)
    phase_failed: bool = False
    systems_retries: int = 3
    systems_retry_delay: float = 2.0


def parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse arguments needed to construct an URL and for connection conditions"""
    sections = [s.name for s in REDFISH_SECTIONS]

    prog, description = __doc__.split("\n\n", maxsplit=1)
    parser = argparse.ArgumentParser(
        prog=prog, description=description, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--debug",
        "-d",
        action="store_true",
        help="Enable debug mode (keep some exceptions unhandled)",
    )
    parser.add_argument("--verbose", "-v", action="count", default=0)
    parser.add_argument(
        "--vcrtrace",
        "--tracefile",
        default=False,
        action=vcrtrace(
            # result of a refactoring; untested
            filter_headers=[("authorization", "****")],
        ),
    )
    # required
    parser.add_argument(
        "-u", "--user", default=None, help="Username for Redfish Login", required=True
    )
    parser_add_secret_option(
        parser,
        short="-s",
        long=f"--{PASSWORD_OPTION}",
        help="Password for Redfish Login",
        required=True,
    )
    # optional
    parser.add_argument(
        "-P",
        "--proto",
        default="https",
        help="""Use 'http' or 'https' (default=https)""",
    )
    parser.add_argument(
        "-p",
        "--port",
        default=443,
        type=int,
        help="Use alternative port (default: 443)",
    )
    parser.add_argument(
        "-m",
        "--sections",
        type=lambda x: x.split(",") if x else [],
        default=sections,
        help=f"Comma separated list of data to query. \
               Possible values: {','.join(sections)} (default: all)",
    )
    parser.add_argument(
        "-n",
        "--disabled_sections",
        type=lambda x: x.split(",") if x else [],
        default=(),
        help=f"Comma separated list of data to ignore. \
               Possible values: {','.join(sections)} (default: None)",
    )
    parser.add_argument(
        "-c",
        "--cached_sections",
        type=lambda x: x.split(",") if x else [],
        default=(),
        help=f"Comma separated list of sections and times. \
               Possible values: {','.join(sections)} (default: None)",
    )
    parser.add_argument(
        "--verify_ssl",
        action="store_true",
        default=False,
    )
    parser.add_argument(
        "--timeout",
        default=3,
        type=int,
        help="""Timeout in seconds for a connection attempt""",
    )
    parser.add_argument(
        "--retries",
        default=2,
        type=int,
        help="""Number auf connection retries before failing""",
    )
    parser.add_argument(
        "--systems_retries",
        default=3,
        type=int,
        help="""How often to retry fetching the system data (/redfish/v1/Systems) when the
                device returns a transient error (e.g. HTTP 503/404), before aborting the run.
                0 disables retrying (abort immediately).""",
    )
    parser.add_argument(
        "--systems_retry_delay",
        default=2.0,
        type=float,
        help="""Delay in seconds between system-data retries (see --systems_retries).""",
    )
    # required
    parser.add_argument(
        "host",
        metavar="HOSTNAME",
        help="""IP address or hostname of your Redfish compatible BMC""",
    )

    return parser.parse_args(argv)


def _error_messages(response: RestResponse) -> Sequence[Mapping[str, object]]:
    """Message objects of an error response: its @Message.ExtendedInfo, else its code"""
    try:
        body = response.dict
    except JsonDecodingError:
        return []
    error = body.get("error") if isinstance(body, Mapping) else None
    if not isinstance(error, Mapping):
        return []
    if isinstance(extended_info := error.get("@Message.ExtendedInfo"), list):
        return [message for message in extended_info if isinstance(message, Mapping)]
    return [{"MessageId": error.get("code")}]


def _is_retry_message(message: Mapping[str, object]) -> bool:
    if not isinstance(message_id := message.get("MessageId"), str):
        return False
    parts = message_id.split(".")
    return len(parts) >= 2 and (parts[0], parts[-1]) in _RETRY_LATER_MESSAGES


def _is_temporarily_unavailable(response: RestResponse) -> bool:
    return response.status == HTTPStatus.SERVICE_UNAVAILABLE or any(
        _is_retry_message(m) for m in _error_messages(response)
    )


def fetch_data(
    client: RedfishClient, url: str, component: object, timeout: int | None = None
) -> Mapping[str, Any]:
    """fetch a single data object from Redfish

    Raises TemporarilyUnavailable if the device asks us to retry later.
    """
    response_url = client.get(url, timeout=timeout) if timeout else client.get(url, None)
    if response_url.status == HTTPStatus.OK:
        try:
            return response_url.dict
        except JsonDecodingError:
            return {"error": f"{component} data had a JSON decoding problem\n"}

    if _is_temporarily_unavailable(response_url):
        raise TemporarilyUnavailable(f"{url} is temporarily unavailable")
    return {"error": f"{component} data could not be fetched\n"}


def _drop_unavailable(redfishobj: RedfishData, section: str, exc: TemporarilyUnavailable) -> None:
    """Leave out a temporarily unavailable section and its dependents, so Checkmk serves their
    persisted copies"""
    LOGGER.warning(
        "redfish: %(exc)s, leaving out section %(section)s", {"exc": exc, "section": section}
    )
    _leave_out(redfishobj, section)


def _leave_out(redfishobj: RedfishData, section: str) -> None:
    redfishobj.section_data.pop(section, None)
    # fetch no further data of it in this run
    redfishobj.sections.discard(section)
    redfishobj.left_out_sections.add(section)
    for dependent in _DEPENDENT_SECTIONS.get(section, ()):
        _leave_out(redfishobj, dependent)


def fetch_collection(
    client: RedfishClient,
    data: Mapping[str, Any],
    component: object,
    *,
    unavailable_as_error: bool = False,
) -> Sequence[Mapping[str, Any]]:
    """fetch a whole collection from Redfish data

    With `unavailable_as_error`, a temporarily unavailable member becomes an error entry
    instead of failing the whole collection.
    """
    member_list = data.get("Members")
    data_list: list = []
    if not member_list:
        return data_list
    for element in member_list:
        if element.get("@odata.id"):
            try:
                element_data = fetch_data(client, element.get("@odata.id"), component)
            except TemporarilyUnavailable:
                if not unavailable_as_error:
                    raise
                element_data = {"error": f"{component} data is temporarily unavailable\n"}
            data_list.append(element_data)
    return data_list


def _fetch_available_members(
    client: RedfishClient, data: Mapping[str, Any], component: str
) -> tuple[Sequence[Mapping[str, Any]], bool]:
    """fetch a collection, skipping members that are temporarily unavailable

    Also returns whether a member was skipped. Raises TemporarilyUnavailable if a member was
    skipped and none of the others is usable.
    """
    members = []
    skipped = False
    for element in data.get("Members") or ():
        if not (url := element.get("@odata.id")):
            continue
        try:
            members.append(fetch_data(client, url, component))
        except TemporarilyUnavailable as exc:
            LOGGER.warning("redfish: %(exc)s, skipping it", {"exc": exc})
            skipped = True
    if skipped and all("error" in member for member in members):
        raise TemporarilyUnavailable(f"no {component} member is usable")
    return members, skipped


def fetch_entry(redfishobj: RedfishData, entry: Mapping[str, Any], section: str) -> RedfishData:
    """fetch a list entry and add the result"""
    result = fetch_data(redfishobj.redfish_connection, entry["@odata.id"], section)
    if "error" in result:
        return redfishobj
    if "Collection" in result.get("@odata.type", "No Data"):
        members = fetch_collection(redfishobj.redfish_connection, result, section)
        if section in redfishobj.section_data:
            redfishobj.section_data[section].extend(members)
        else:
            redfishobj.section_data.setdefault(section, list(members))
    elif section in redfishobj.section_data:
        redfishobj.section_data[section].append(result)
    else:
        redfishobj.section_data.setdefault(
            section,
            [
                result,
            ],
        )
    return redfishobj


def fetch_list_of_elements(
    redfishobj: RedfishData,
    fetching_sections: Iterable[str],
    sections: Container[str],
    data: Mapping[str, Any],
) -> RedfishData:
    """fetch a list of single elements from Redfish"""

    for section in fetching_sections:
        if section not in sections:
            continue
        if section not in data:
            continue

        fetch_result = data.get(section)
        if not fetch_result:
            continue
        try:
            if isinstance(fetch_result, Mapping):
                fetch_entry(redfishobj, fetch_result, section)
            else:
                for entry in fetch_result:
                    fetch_entry(redfishobj, entry, section)
        except TemporarilyUnavailable as exc:
            _drop_unavailable(redfishobj, section, exc)
        except Exception:
            if redfishobj.debug:
                raise
            LOGGER.exception(
                "redfish: failed fetching list section %(section)s", {"section": section}
            )
            _leave_out(redfishobj, section)
    return redfishobj


def fetch_sections(
    redfishobj: RedfishData,
    fetching_sections: Iterable[str],
    sections: Container[str],
    data: Mapping[str, Any],
) -> RedfishData:
    """fetch a single section of Redfish data"""
    for section in fetching_sections:
        if section not in sections:
            continue
        if section not in data:
            continue
        if not data.get(section, {}):
            continue
        section_url = data.get(section, {}).get("@odata.id")
        if not section_url:
            continue
        try:
            section_data = fetch_data(redfishobj.redfish_connection, section_url, section)
            if section_data.get("Members@odata.count") == 0:
                continue
            if "Collection" in section_data.get("@odata.type", {}):
                if section_data.get("Members@odata.count", 0) != 0:
                    result = fetch_collection(redfishobj.redfish_connection, section_data, section)
                    if section in redfishobj.section_data:
                        redfishobj.section_data[section].extend(result)
                    else:
                        redfishobj.section_data.setdefault(section, list(result))
            elif section in redfishobj.section_data:
                redfishobj.section_data[section].append(section_data)
            else:
                redfishobj.section_data.setdefault(
                    section,
                    [
                        section_data,
                    ],
                )
        except TemporarilyUnavailable as exc:
            _drop_unavailable(redfishobj, section, exc)
        except Exception:
            if redfishobj.debug:
                raise
            LOGGER.exception("redfish: failed fetching section %(section)s", {"section": section})
            _leave_out(redfishobj, section)
    return redfishobj


def fetch_hpe_smartstorage(
    redfishobj: RedfishData, link_list: Mapping[str, Mapping[str, str]], sections: Collection[str]
) -> RedfishData:
    """fetch hpe smartstorage sections"""
    storage_link = link_list.get("SmartStorage", None)
    if storage_link and "SmartStorage" in sections:
        try:
            result = fetch_data(
                redfishobj.redfish_connection, storage_link["@odata.id"], "SmartStorage"
            )
        except TemporarilyUnavailable as exc:
            _drop_unavailable(redfishobj, "SmartStorage", exc)
            return redfishobj
        storage_links = result["Links"]
        assert not isinstance(storage_links, str)
        storage_sections = [
            "ArrayControllers",
            "HostBusAdapters",
        ]
        controller_sections = [
            "LogicalDrives",
            "PhysicalDrives",
        ]
        resulting_sections = list(set(storage_sections).intersection(sections))
        fetch_sections(redfishobj, resulting_sections, sections, storage_links)
        for element in redfishobj.section_data.get("ArrayControllers", []):
            contrl_links = element.get("Links", {})
            assert isinstance(contrl_links, Mapping)
            resulting_sections = list(set(controller_sections).intersection(sections))
            fetch_sections(redfishobj, resulting_sections, sections, contrl_links)
    return redfishobj


def fetch_extra_data(
    redfishobj: RedfishData,
    data_model: str,
    extra_links: Collection[str],
    sections: Collection[str],
    data: Mapping[str, Any],
) -> RedfishData:
    """fetch manufacturer specific data"""
    link_list: dict = {}
    link_data = data.get("Oem", {}).get(data_model, {}).get("Links", {})
    if link_data:
        for entry in link_data:
            if entry in extra_links:
                link_list.setdefault(entry, link_data.get(entry))
        if "SmartStorage" in link_list:
            fetch_hpe_smartstorage(redfishobj, link_list, sections)
            link_list.pop("SmartStorage")
        fetch_sections(redfishobj, extra_links, sections, link_list)
    return redfishobj


def _has_error_entry(data: object) -> bool:
    """an entry of the section is an error placeholder"""
    entries = data if isinstance(data, list) else [data]
    return any(isinstance(entry, Mapping) and "error" in entry for entry in entries)


def _is_complete(redfishobj: RedfishData, section: str) -> bool:
    """every entry the section's data comes from could be fetched"""
    if section in redfishobj.incomplete_sections:
        return False
    return all(
        not _has_error_entry(redfishobj.section_data.get(parent, []))
        and _is_complete(redfishobj, parent)
        for parent, dependents in _DEPENDENT_SECTIONS.items()
        if section in dependents
    )


def _emit_section(redfishobj: RedfishData, section: str, data: object) -> None:
    """Write one section header + JSON bodies to stdout and flush. No-op if already emitted."""
    if section in redfishobj.emitted_sections:
        return
    cachetime = redfishobj.cache_timestamp_per_section.get(section)
    section_header = _make_section_header(
        f"redfish_{section.lower()}",
        separator="\0",
        cachetime=cachetime,
        validity=redfishobj.cache_per_section.get(section),
        # persist only fresh and complete data without errors: Checkmk serves it if the
        # section is left out
        persist_until=(
            None
            if cachetime or _has_error_entry(data) or not _is_complete(redfishobj, section)
            else int(time.time()) + _MAX_STALE_AGE
        ),
    )
    content = data if isinstance(data, list) else [data]
    sys.stdout.write(f"{section_header}\n")
    for entry in content:
        sys.stdout.write(f"{json.dumps(entry, sort_keys=True)}\n")
    sys.stdout.flush()
    redfishobj.emitted_sections.add(section)


def _emit_pending(redfishobj: RedfishData) -> None:
    """Emit every collected section that hasn't been written yet."""
    for section, data in list(redfishobj.section_data.items()):
        _emit_section(redfishobj, section, data)


@contextlib.contextmanager
def _phase(redfishobj: RedfishData, name: str, section: str | None = None) -> Iterator[None]:
    """Run a fetch phase. Flush collected sections in `finally`; re-raise only on --debug.

    A phase that fetches a single `section` leaves it out if fetching it fails; any other
    phase aborts the run if the device is temporarily unavailable.
    """
    try:
        yield
    except TemporarilyUnavailable as exc:
        if section is None:
            raise
        _drop_unavailable(redfishobj, section, exc)
    except Exception:
        if redfishobj.debug:
            raise
        LOGGER.exception("redfish: failure during phase %(name)s", {"name": name})
        if section is None:
            redfishobj.phase_failed = True
        else:
            _leave_out(redfishobj, section)
    finally:
        _emit_pending(redfishobj)


def _fetch_systems(redfishobj: RedfishData, systems_url: str) -> Sequence[Mapping[str, Any]]:
    """Fetch the Systems collection and its members, retrying transient failures.

    ``/redfish/v1/Systems`` is the parent of every system-scoped section (Memory,
    Processors, Storage, Drives, Volumes, Ethernet/NetworkInterfaces). Some BMCs
    (notably Dell iDRAC) intermittently answer it with a fast HTTP 503/404. If we
    just continued, the run would emit a *successful* but incomplete dataset and
    the affected services would vanish in the monitoring.

    Instead we retry up to ``redfishobj.systems_retries`` times (sleeping
    ``redfishobj.systems_retry_delay`` between attempts) and, if it still cannot be
    fetched, raise ``CannotRecover``. That makes the agent exit non-zero, so Checkmk
    keeps the previously monitored data instead of dropping the services. A 503/404
    is a fast response, so the retries add at most delay*retries seconds.
    """

    def _unusable(col: Mapping[str, Any], data: Sequence[Mapping[str, Any]]) -> bool:
        # Treat as failure when the collection errored, no members came back, or
        # every member is an error. A mix (at least one usable system) is fine.
        return "error" in col or not data or all("error" in entry for entry in data)

    for attempt in range(redfishobj.systems_retries + 1):
        if attempt:
            LOGGER.warning(
                "redfish: %(systems_url)s unusable, retry %(attempt)d/%(retries)d in %(delay).1fs",
                {
                    "systems_url": systems_url,
                    "attempt": attempt,
                    "retries": redfishobj.systems_retries,
                    "delay": redfishobj.systems_retry_delay,
                },
            )
            time.sleep(redfishobj.systems_retry_delay)
        try:
            systems_col = fetch_data(redfishobj.redfish_connection, systems_url, "System")
        except TemporarilyUnavailable:
            continue
        # a system that is not ready yet must not make the others unusable
        systems_data = fetch_collection(
            redfishobj.redfish_connection, systems_col, "System", unavailable_as_error=True
        )
        if not _unusable(systems_col, systems_data):
            return systems_data

    raise CannotRecover(
        f"ERROR: {systems_url} could not be fetched after {redfishobj.systems_retries} "
        "retries (transient device error); aborting to preserve previously "
        "monitored data"
    )


def get_information(storage: Storage, redfishobj: RedfishData) -> Literal[0]:
    """get a the information from the Redfish management interface"""
    load_section_data(storage, redfishobj)
    requested = set(redfishobj.sections)
    # PowerSupplies has no selection of its own, it comes with PowerSubsystem
    if "PowerSubsystem" in requested:
        requested.add("PowerSupplies")
    redfishobj.base_data = fetch_data(redfishobj.redfish_connection, "/redfish/v1", "Base")

    redfishobj.vendor_data = (vendor_data := detect_vendor(redfishobj.base_data))

    manager_url = redfishobj.base_data.get("Managers", {}).get("@odata.id")
    chassis_url = redfishobj.base_data.get("Chassis", {}).get("@odata.id")
    systems_url = redfishobj.base_data.get("Systems", {}).get("@odata.id")

    # Some BMCs (e.g. LITEON) don't advertise Systems/Chassis in the service root
    # but still serve the endpoints. Try the standard paths before giving up.
    if not systems_url:
        probe = redfishobj.redfish_connection.get("/redfish/v1/Systems", None)
        if probe.status == HTTPStatus.OK:
            systems_url = "/redfish/v1/Systems"
    if not chassis_url:
        probe = redfishobj.redfish_connection.get("/redfish/v1/Chassis", None)
        if probe.status == HTTPStatus.OK:
            chassis_url = "/redfish/v1/Chassis"

    if not systems_url or not chassis_url:
        raise CannotRecover(
            "ERROR: probably not a Redfish computer system - missing Systems or Chassis information"
        )

    data_model = ""
    manager_data: Sequence[Mapping[str, Any]] = []

    # fetch managers
    if manager_url:
        if vendor_data.expand_string:
            manager_col = fetch_data(
                redfishobj.redfish_connection,
                manager_url + vendor_data.expand_string,
                "Manager",
            )
            manager_data = manager_col.get("Members", [])
        else:
            manager_col = fetch_data(redfishobj.redfish_connection, manager_url, "Manager")
            manager_data, _skipped = _fetch_available_members(
                redfishobj.redfish_connection, manager_col, "Manager"
            )

        for element in manager_data:
            data_model = str(list(element.get("Oem", {"Unknown": "Unknown model"}).keys())[0])
            if not vendor_data.firmware_version:
                vendor_data.firmware_version = element.get("FirmwareVersion", "")

    labels = {
        "cmk/os_family": "redfish",
        "cmk/os_name": vendor_data.version,
        "cmk/os_platform": vendor_data.name,
        "cmk/os_type": "redfish",
        "cmk/os_version": vendor_data.firmware_version,
    }
    sys.stdout.write(f"<<<labels:sep(0)>>>\n{json.dumps({k: v for k, v in labels.items() if v})}\n")

    # fetch systems
    systems_data = _fetch_systems(redfishobj, systems_url)

    if data_model in ["Hpe", "Hp"]:
        data_model_links = []
        for system in systems_data:
            system_oem_links = list(
                system.get("Oem", ())
                .get(data_model, {"Unknown": "Unknown model"})
                .get("Links", {})
                .keys()
            )
            data_model_links.extend(system_oem_links)
        extra_links = list(set(data_model_links).intersection(redfishobj.sections))
    else:
        extra_links = []

    with _phase(redfishobj, "firmware-inventory-hp", section="FirmwareInventory"):
        if data_model in ["Hp"] and ("FirmwareInventory" in redfishobj.sections):
            try:
                res_dir = redfishobj.base_data["Oem"][data_model]["Links"]["ResourceDirectory"][
                    "@odata.id"
                ]
            except KeyError:
                res_dir = None

            if res_dir:
                res_data = fetch_data(redfishobj.redfish_connection, res_dir, "ResourceDirectory")
                res_instances = res_data.get("Instances", [])
                assert not isinstance(res_instances, str)
                for instance in res_instances:
                    if "#FwSwVersionInventory." in instance.get(
                        "@odata.type", ""
                    ) and "FirmwareInventory" in instance.get("@odata.id", ""):
                        firmwares = fetch_data(
                            redfishobj.redfish_connection,
                            instance["@odata.id"] + vendor_data.expand_string,
                            "FirmwareDirectory",
                        )
                        if firmwares.get("Current"):
                            redfishobj.sections.remove("FirmwareInventory")
                            redfishobj.section_data.setdefault("FirmwareInventory", firmwares)

    if manager_data:
        sys.stdout.write("<<<redfish_manager:sep(0)>>>\n")
        sys.stdout.write(f"{json.dumps(manager_data, sort_keys=True)}\n")

    sys.stdout.write("<<<redfish_system:sep(0)>>>\n")
    sys.stdout.write(f"{json.dumps(systems_data, sort_keys=True)}\n")
    sys.stdout.flush()

    systems_sections = list(
        {
            "FirmwareInventory",
            "EthernetInterfaces",
            "NetworkInterfaces",
            "Processors",
            "Storage",
            "Memory",
        }.union(extra_links)
    )
    systems_sub_sections = [
        "Drives",
        "Volumes",
    ]

    resulting_sections = list(set(systems_sections).intersection(redfishobj.sections))
    update_service = redfishobj.base_data.get("UpdateService")
    with _phase(redfishobj, "firmware-inventory", section="FirmwareInventory"):
        if (
            "FirmwareInventory" in resulting_sections
            and isinstance(update_service, Mapping)
            and "@odata.id" in update_service
        ):
            firmware_url = (
                update_service["@odata.id"],
                "/FirmwareInventory",
                (vendor_data.expand_string if vendor_data.expand_string else ""),
            )
            if vendor_data.expand_string:
                firmwares = fetch_data(
                    redfishobj.redfish_connection,
                    "".join(firmware_url),
                    "FirmwareDirectory",
                    timeout=40,
                )
                if "error" in firmwares:
                    _leave_out(redfishobj, "FirmwareInventory")
                elif members := firmwares.get("Members"):
                    assert not isinstance(members, str)
                    redfishobj.section_data.setdefault(
                        "FirmwareInventory",
                        members,
                    )
            else:
                firmware_col = fetch_data(
                    redfishobj.redfish_connection,
                    "".join(firmware_url),
                    "FirmwareDirectory",
                )
                if "error" in firmware_col:
                    _leave_out(redfishobj, "FirmwareInventory")
                else:
                    firmware_members = fetch_collection(
                        redfishobj.redfish_connection, firmware_col, "Manager"
                    )
                    redfishobj.section_data.setdefault("FirmwareInventory", list(firmware_members))

    if _has_error_entry(systems_data):
        redfishobj.incomplete_sections.update(resulting_sections)
    with _phase(redfishobj, "systems"):
        for system in systems_data:
            if data_model in ["Hpe", "Hp"] and "SmartStorage" in resulting_sections:
                if isinstance((fv := vendor_data.firmware_version), str) and fv.startswith("3."):
                    resulting_sections.remove("SmartStorage")
                elif "Storage" in resulting_sections:
                    resulting_sections.remove("Storage")
            fetch_sections(redfishobj, resulting_sections, redfishobj.sections, system)
            if "Storage" in redfishobj.section_data:
                storage_data = redfishobj.section_data["Storage"]
                if isinstance(storage_data, list):
                    for entry in storage_data:
                        if entry.get("error"):
                            continue
                        if (
                            entry.get("Drives@odata.count", 0) != 0
                            or len(entry.get("Drives", [])) >= 1
                        ):
                            fetch_list_of_elements(
                                redfishobj, systems_sub_sections, redfishobj.sections, entry
                            )
                else:
                    fetch_list_of_elements(
                        redfishobj, systems_sub_sections, redfishobj.sections, storage_data
                    )

            if extra_links:
                fetch_extra_data(redfishobj, data_model, extra_links, redfishobj.sections, system)

    chassis_data: Sequence[Mapping[str, Any]] = []
    with _phase(redfishobj, "chassis"):
        chassis_col = fetch_data(redfishobj.redfish_connection, chassis_url, "Chassis")
        chassis_data, chassis_skipped = _fetch_available_members(
            redfishobj.redfish_connection, chassis_col, "Chassis"
        )
        sys.stdout.write("<<<redfish_chassis:sep(0)>>>\n")
        sys.stdout.write(f"{json.dumps(chassis_data, sort_keys=True)}\n")
        sys.stdout.flush()

        legacy_environment = ("Power", "Thermal")
        modern_environment = (
            "Sensors",
            "ThermalSubsystem",
            "PowerSubsystem",
            "EnvironmentMetrics",
        )

        has_legacy = any(isinstance(chassis.get("Power"), dict) for chassis in chassis_data)
        chassis_sections = list(legacy_environment if has_legacy else modern_environment)
        chassis_sections.append("NetworkAdapters")
        if chassis_skipped or _has_error_entry(chassis_data):
            # the missing chassis may be the only one with the legacy sections
            redfishobj.incomplete_sections.update(
                (*legacy_environment, *modern_environment, "NetworkAdapters")
            )

        resulting_sections = list(set(chassis_sections).intersection(redfishobj.sections))
        for chassis in chassis_data:
            fetch_sections(redfishobj, resulting_sections, redfishobj.sections, chassis)

    # Traverse PowerSubsystem → PowerSupplies (similar to Storage → Drives)
    with _phase(redfishobj, "powersupplies", section="PowerSupplies"):
        for ps_entry in redfishobj.section_data.get("PowerSubsystem", []):
            if ps_entry.get("error"):
                continue
            ps_supplies = ps_entry.get("PowerSupplies", {})
            if not isinstance(ps_supplies, dict) or "@odata.id" not in ps_supplies:
                continue
            supplies_data = fetch_data(
                redfishobj.redfish_connection, ps_supplies["@odata.id"], "PowerSupplies"
            )
            if "Collection" not in supplies_data.get("@odata.type", ""):
                continue
            members = fetch_collection(
                redfishobj.redfish_connection, supplies_data, "PowerSupplies"
            )
            if members:
                redfishobj.section_data.setdefault("PowerSupplies", []).extend(members)

    # a section fetched without data is emitted empty, else Checkmk serves its persisted copy;
    # after a failed phase, missing sections may just not have been fetched, and an incomplete
    # one may have been in an entry that could not be fetched
    if not redfishobj.phase_failed:
        for section in requested - redfishobj.left_out_sections:
            if _is_complete(redfishobj, section):
                redfishobj.section_data.setdefault(section, [])
    _emit_pending(redfishobj)
    store_section_data(storage, redfishobj)
    return 0


def store_section_data(storage: Storage, redfishobj: RedfishData) -> None:
    """save section data to file"""
    for section in redfishobj.section_data:
        if not redfishobj.cache_per_section.get(section):
            continue
        if redfishobj.cache_timestamp_per_section.get(section):
            continue

        storage.write(
            section,
            json.dumps(
                {
                    "timestamp": int(time.time()),
                    "data": redfishobj.section_data.get(section),
                }
            ),
        )


def load_section_data(storage: Storage, redfishobj: RedfishData) -> RedfishData:
    """load section data from file"""
    timestamps = {}
    for key, value in redfishobj.cache_per_section.items():
        if (raw := storage.read(key, None)) is None:
            continue
        try:
            store_data = json.loads(raw)
        except json.JSONDecodeError:
            storage.unset(key)
            continue
        current_time = int(time.time())
        if store_data["timestamp"] + value < current_time:
            continue
        if key not in redfishobj.sections:
            continue
        timestamps[key] = store_data["timestamp"]
        redfishobj.section_data.setdefault(key, store_data["data"])
        redfishobj.sections.remove(key)

    redfishobj.cache_timestamp_per_section = timestamps
    return redfishobj


def get_session(args: argparse.Namespace) -> RedfishData:
    """create a Redfish session with given arguments"""
    try:
        redfish_host = f"{args.proto}://{args.host}:{args.port}"
        # Create a Redfish client object
        redfishobj = RedfishData(
            hostname=f"{args.host}_{args.port}",
            use_cache=False,
            redfish_connection=RedfishClient(
                redfish_client(
                    base_url=redfish_host,
                    username=args.user,
                    password=resolve_secret_option(args, PASSWORD_OPTION).reveal(),
                    cafile="",
                    default_prefix="/redfish/v1",
                    timeout=args.timeout,
                    max_retry=args.retries,
                )
            ),
        )
        redfishobj.redfish_connection.make_session(
            ObfuscatedStorage(AGENT, redfishobj.hostname, Obfuscator()), auth="session"
        )

    except ServerDownOrUnreachableError as excp:
        raise CannotRecover(
            f"Server not reachable or does not support RedFish. Error message: {excp}"
        ) from excp
    except RetriesExhaustedError as excp:
        raise CannotRecover(f"Too many retries for connection attempt: {excp}") from excp
    except InvalidCredentialsError as excp:
        raise CannotRecover(str(excp))
    except SessionCreationError as excp:
        raise CannotRecover(f"Login failed: {excp}") from excp

    return redfishobj


def agent_redfish_main(args: argparse.Namespace) -> int:
    """main function for the special agent"""

    if not args.verify_ssl:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    # Start Redfish Session Object
    redfishobj = get_session(args)
    redfishobj.debug = args.debug
    redfishobj.systems_retries = args.systems_retries
    redfishobj.systems_retry_delay = args.systems_retry_delay
    redfishobj.cache_per_section = {
        n: int(m) for n, m, *_ in (element.split("-") for element in args.cached_sections)
    }
    redfishobj.sections = {n for n in args.sections if n not in args.disabled_sections}
    get_information(Storage(AGENT, args.host), redfishobj)
    # logout not needed anymore if no problem - session saved to file
    # logout is done if some query fails
    # REDFISHOBJ.logout()

    return 0


@report_agent_crashes(AGENT, __version__)
def main() -> int:
    """Main entry point to be used"""
    args = parse_arguments(sys.argv[1:])
    try:
        return agent_redfish_main(args)
    except CannotRecover as e:
        sys.stderr.write(f"{e}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
