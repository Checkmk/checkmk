#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""agent_veeam

Checkmk special agent for Veeam Backup & Replication.

Queries the REST API of a Veeam backup server over the network, so that nothing
has to be installed on the backup server itself.
"""

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import override

import requests
import requests.auth
import urllib3
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel

from cmk.password_store.v1 import (
    Obfuscator,
    parser_add_secret_option,
    resolve_secret_option,
    Secret,
)
from cmk.plugins.veeam.lib import parse_iso8601_epoch
from cmk.plugins.veeam.special_agent.api_revisions import (
    API_REVISIONS,
    ApiRevision,
    in_section_format,
    MIN_VEEAM_VERSION,
)
from cmk.server_side_programs.v1 import (
    AgentMessages,
    HostnameValidationAdapter,
    ObfuscatedStorage,
    report_agent_crashes,
    Storage,
    vcrtrace,
)

AGENT = "veeam"

_LOGGER = logging.getLogger(__name__)

__version__ = "3.0.0-beta.1"

PASSWORD_OPTION = "password"

TOKEN_PATH = "/api/oauth2/token"

TOKEN_STORAGE_KEY = "token"
MIN_TOKEN_VALIDITY = 60
"""Seconds a stored access token must still be valid to be reused at agent start."""


@dataclass(frozen=True, kw_only=True)
class Fetched:
    """A section rendered with its `<<<name:sep(0)>>>` header: for the Veeam server
    itself (`own`) and per piggyback host (`piggyback`, without the host envelope)."""

    own: str = ""
    piggyback: Mapping[str, str] = field(default_factory=dict)


type FetchStrategy = Callable[["VeeamClient", str], Fetched]
"""Fetches a section's data and renders it. Takes the client and the section name;
which API path(s) to call is baked into the strategy itself."""

type Section = tuple[str, FetchStrategy]
"""The agent section name and how to fetch it."""


class TerminateAgent(RuntimeError):
    """An error that makes the whole run pointless.

    Terminate the agent with a user facing message, but do not create a crash report.
    """


class AccessDenied(RuntimeError):
    """The Veeam user may not read an endpoint (HTTP 403)."""

    def __init__(self, path: str) -> None:
        self.endpoint = path.split("?", 1)[0]
        super().__init__(f"Access to {self.endpoint} was denied (HTTP 403)")


class VeeamApiError(RuntimeError):
    """The REST API answered a request with an HTTP error."""

    def __init__(self, path: str, response: requests.Response) -> None:
        self.status = response.status_code
        self.code, self.message = self._code_and_message(response)
        super().__init__(f"Request to {path} failed with HTTP {self.status}: {self.message}")

    @staticmethod
    def _code_and_message(response: requests.Response) -> tuple[str, str]:
        try:
            body = response.json()
        except requests.JSONDecodeError:
            return "", response.text.strip() or (response.reason or "")
        if not isinstance(body, dict):
            return "", str(body)
        return str(body.get("errorCode") or ""), str(body.get("message") or "")


class _TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int


class _StoredToken(BaseModel):
    owner: str
    """The user and server the token was issued for."""
    access_token: str
    refresh_token: str
    """Can be used only once, and outlives the access token (14 days by default)."""
    expires_at: float
    """Expiry of the access token, as local unix time: immune to clock skew with the server."""
    api_version: ApiRevision
    """The REST API revision the token was issued with, used for every request with it."""


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    prog, description = __doc__.split("\n\n", maxsplit=1)
    parser = argparse.ArgumentParser(prog=prog, description=description)

    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--vcrtrace",
        default=False,
        action=vcrtrace(
            filter_headers=[("Authorization", None)],
            filter_post_data_parameters=[("password", None), ("refresh_token", None)],
        ),
        help="WARNING: the token response is recorded unfiltered, so the trace file "
        "contains a live access token and refresh token. Treat it as a credential.",
    )
    parser.add_argument("--user", required=True, help="Veeam user name")
    parser_add_secret_option(
        parser, long=f"--{PASSWORD_OPTION}", required=True, help="Password of the Veeam user"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=443,
        help="Port of the Veeam REST API (default: 443)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Timeout in seconds for each request to the REST API (default: 30)",
    )

    tls = parser.add_mutually_exclusive_group(required=True)
    tls.add_argument(
        "--cert-server-name",
        help="Validate the server certificate against this host name",
    )
    tls.add_argument(
        "--disable-cert-verification",
        action="store_true",
        help="Do not verify the server certificate",
    )

    parser.add_argument(
        "--sections",
        type=_parse_sections,
        default=[name for name, _ in SECTIONS],
        metavar="SECTION,...",
        help=(
            "Comma-separated list of sections to fetch (default: all). A selected "
            "section that cannot be fetched terminates the agent."
        ),
    )

    parser.add_argument("address", help="Address of the Veeam backup server")

    return parser.parse_args(argv)


def base_url(address: str, port: int) -> str:
    return f"https://{address}:{port}"


def create_session(url: str, cert_server_name: str | None) -> requests.Session:
    """Build the session used for all API calls.

    We may be talking to an IP address while the certificate is issued for a host
    name, so certificate validation is pinned to `cert_server_name` rather than to
    whatever we dialled.
    """
    session = requests.Session()
    if cert_server_name is None:
        session.verify = False
        # The user opted out of verification; warning on every request is just noise.
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    else:
        session.mount(url, HostnameValidationAdapter(cert_server_name))
    return session


class VeeamApi:
    """The transport for all requests to the REST API, with or without a token."""

    def __init__(
        self,
        session: requests.Session,
        url: str,
        *,
        cert_server_name: str | None,
        timeout: int,
    ) -> None:
        self._session = session
        self.url = url
        self._cert_server_name = cert_server_name
        self._timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        data: Mapping[str, str] | None = None,
        auth: requests.auth.AuthBase | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> requests.Response:
        try:
            # Pass `verify` explicitly, otherwise REQUESTS_CA_BUNDLE would override it.
            return self._session.request(
                method,
                f"{self.url}{path}",
                timeout=self._timeout,
                verify=self._session.verify,
                data=data,
                auth=auth,
                headers=headers,
            )
        except requests.exceptions.SSLError as exc:
            if self._cert_server_name is None:
                raise TerminateAgent(
                    f"The TLS handshake with the Veeam backup server at {self.url} failed ({exc})"
                ) from exc
            raise TerminateAgent(
                f"The certificate of the Veeam backup server was rejected: it could not be "
                f"validated against the host name '{self._cert_server_name}'. Configure the "
                f"correct certificate server name or disable certificate verification in the "
                f"rule ({exc})"
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise TerminateAgent(
                f"The Veeam backup server at {self.url} did not answer {method} {path} "
                f"within {self._timeout} seconds"
            ) from exc
        except requests.exceptions.ConnectionError as exc:
            raise TerminateAgent(
                f"The Veeam backup server at {self.url} is unreachable ({exc})"
            ) from exc


class VeeamAuth(requests.auth.AuthBase):
    """Owns the access token: reuses the stored one, refreshes it, or logs in with the password.

    Pass it as `auth` to each API request rather than setting it on the session, so that
    the token requests themselves go out without it.
    """

    def __init__(
        self,
        api: VeeamApi,
        *,
        secrets: ObfuscatedStorage[Secret[str]],
        user: str,
        password: Secret[str],
        revisions: Sequence[ApiRevision] = API_REVISIONS,
    ) -> None:
        self._api = api
        self._revisions = revisions
        self._secrets = secrets
        self._user = user
        self._password = password
        self._owner = f"{user}@{api.url}"
        self._token: _StoredToken | None = None

    @override
    def __call__(self, r: requests.PreparedRequest) -> requests.PreparedRequest:
        if self._token is None:
            # The request goes out unauthenticated; its 401 triggers renew().
            r.headers["x-api-version"] = self._revisions[0]
        else:
            r.headers["x-api-version"] = self._token.api_version
            r.headers["Authorization"] = f"Bearer {self._token.access_token}"
        return r

    @property
    def api_version(self) -> ApiRevision | None:
        """The revision of the current token, or None before the login."""
        return None if self._token is None else self._token.api_version

    def _load_token(self) -> _StoredToken | None:
        if (raw := self._secrets.read(TOKEN_STORAGE_KEY, None)) is None:
            return None
        try:
            token = _StoredToken.model_validate_json(raw.reveal())
        except ValidationError:
            return None
        return token if token.owner == self._owner else None

    def _request_token(self, data: Mapping[str, str], api_version: ApiRevision) -> _StoredToken:
        requested_at = time.time()
        response = self._api.request(
            "POST", TOKEN_PATH, data=data, headers={"x-api-version": api_version}
        )
        if not response.ok:
            raise VeeamApiError(TOKEN_PATH, response)
        try:
            token = _TokenResponse.model_validate_json(response.content)
        except ValidationError as exc:
            raise TerminateAgent(
                "The Veeam REST API returned an invalid access token response"
            ) from exc
        stored = _StoredToken(
            owner=self._owner,
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=requested_at + token.expires_in,
            api_version=api_version,
        )
        # Store right away: the refresh token we just used is gone for good.
        self._secrets.write(TOKEN_STORAGE_KEY, Secret(stored.model_dump_json()))
        return stored

    def _refresh(self, token: _StoredToken) -> _StoredToken | None:
        try:
            return self._request_token(
                {"grant_type": "refresh_token", "refresh_token": token.refresh_token},
                token.api_version,
            )
        except VeeamApiError as exc:
            if 400 <= exc.status < 500:
                # Expired, already used or revoked. The password login will tell if it's worse.
                return None
            raise TerminateAgent(
                f"Refreshing the access token at the Veeam REST API failed with HTTP "
                f"{exc.status}: {exc.message}"
            ) from exc

    def _login(self) -> _StoredToken:
        """Log in with the newest of `revisions` the backup server supports."""
        credentials = {
            "grant_type": "password",
            "username": self._user,
            "password": self._password.reveal(),
        }
        for api_version in self._revisions:
            try:
                return self._request_token(credentials, api_version)
            except VeeamApiError as exc:
                if exc.status == HTTPStatus.BAD_REQUEST and exc.code == "NotImplemented":
                    unsupported = exc
                    continue
                if exc.status == HTTPStatus.UNAUTHORIZED:
                    raise TerminateAgent(
                        f"Authentication at the Veeam REST API failed for user '{self._user}': "
                        f"{exc.message}. Check the user name and password. After repeated "
                        "failed logins, Veeam may lock the user and then reject even the correct "
                        "password until the user is unlocked"
                    ) from exc
                raise TerminateAgent(
                    f"Login at the Veeam REST API failed with HTTP {exc.status}: {exc.message}"
                ) from exc
        raise TerminateAgent(
            f"The Veeam backup server supports none of the REST API versions "
            f"{', '.join(self._revisions)}. Veeam Backup & Replication {MIN_VEEAM_VERSION} or "
            f"later is required (server: {unsupported.message})"
        ) from unsupported

    def renew(self) -> None:
        """Replace the current token: spend its refresh token, fall back to the password.

        A refreshed token keeps the revision it was issued with; only the password login
        negotiates the revision.
        """
        refreshed = self._refresh(self._token) if self._token is not None else None
        self._token = refreshed if refreshed is not None else self._login()

    def authenticate(self) -> None:
        """Reuse the stored access token if it is still valid long enough, renew it otherwise."""
        self._token = self._load_token()
        if self._token is None or self._token.expires_at - time.time() < MIN_TOKEN_VALIDITY:
            self.renew()


class VeeamClient:
    def __init__(self, api: VeeamApi, auth: VeeamAuth, storage: Storage) -> None:
        self._api = api
        self._auth = auth
        self.storage = storage
        self._lists: dict[tuple[str, str], list[object]] = {}

    def get(self, path: str) -> object:
        response = self._api.request("GET", path, auth=self._auth)
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            # The token expired mid-run or was revoked: renew it and try once more.
            self._auth.renew()
            response = self._api.request("GET", path, auth=self._auth)
        if response.ok:
            # Whichever revision the server answered in, as the sections need it.
            body = response.json()
            if (revision := self._auth.api_version) is None:
                return body
            return in_section_format(revision, path, body)
        error = VeeamApiError(path, response)
        if error.status == HTTPStatus.UNAUTHORIZED:
            raise TerminateAgent(
                f"The Veeam REST API rejected the session on {path}: {error.message}"
            ) from error
        if error.status == HTTPStatus.FORBIDDEN:
            raise AccessDenied(path) from error
        raise TerminateAgent(str(error)) from error

    def get_all(self, path: str, limit: int | None = None, extra_params: str = "") -> list[object]:
        """Fetch every page of a `data`/`pagination` endpoint and merge them.

        `extra_params` is appended verbatim to every page's query string, e.g.
        "&typeFilter=Backup"; it must already be percent-encoded where needed.

        The result is kept for the lifetime of this client (one agent run), so
        sections requesting the same list (e.g. /api/v1/jobs/states) share one
        fetch and see the same snapshot. `limit` only sets the page size, not
        the merged result, so it is not part of the cache key.
        """
        key = (path, extra_params)
        if (cached := self._lists.get(key)) is None:
            cached = self._lists[key] = self._fetch_all_pages(path, limit, extra_params)
        return list(cached)

    def _fetch_all_pages(self, path: str, limit: int | None, extra_params: str) -> list[object]:
        items: list[object] = []
        skip = 0
        page_size = "" if limit is None else f"&limit={limit}"
        while True:
            page = self.get(f"{path}?skip={skip}{page_size}{extra_params}")
            if not isinstance(page, dict) or "data" not in page or "pagination" not in page:
                raise TerminateAgent(f"Request to {path} did not return a paginated data list")
            batch = page["data"]
            total = page["pagination"]["total"]
            if not batch and len(items) < total:
                raise TerminateAgent(
                    f"Request to {path} returned an empty page before reaching {total} total items"
                )
            items.extend(batch)
            # Advance by the number of items actually returned, not the requested page size
            skip += len(batch)
            if len(items) >= total:
                return items


def fetch_object(path: str) -> FetchStrategy:
    """A single-object endpoint (no `data`/`pagination` envelope), e.g. /api/v1/serverInfo."""

    def _fetch(client: VeeamClient, name: str) -> Fetched:
        return Fetched(own=f"<<<{name}:sep(0)>>>\n{json.dumps(client.get(path))}\n")

    return _fetch


def fetch_list(path: str) -> FetchStrategy:
    """A `data`/`pagination` endpoint, fetched to completion, one item per line."""

    def _fetch(client: VeeamClient, name: str) -> Fetched:
        return Fetched(
            own=f"<<<{name}:sep(0)>>>\n"
            + "".join(f"{json.dumps(item)}\n" for item in client.get_all(path))
        )

    return _fetch


class _ApiItem(BaseModel):
    """An item of a REST API list, with the API's camelCase field names. A field is
    required exactly when the API schema (/swagger/v1.3-rev1/swagger.json) requires it."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
    )


def _parse_items[Item: _ApiItem](model: type[Item], items: Iterable[object]) -> list[Item]:
    """The items that fit `model`; one that doesn't is skipped rather than fatal."""
    parsed: list[Item] = []
    for item in items:
        try:
            parsed.append(model.model_validate(item))
        except ValidationError as exc:
            _LOGGER.debug(
                "Skipping an item that does not fit %(model)s: %(error)s",
                {"model": model.__name__, "error": exc},
            )
    return parsed


class _Backup(_ApiItem):
    """An item of GET /api/v1/backups."""

    id: str
    job_id: str | None = None


class _SessionProgress(_ApiItem):
    """The `sessionProgress` of a job in GET /api/v1/jobs/states: totals of its current
    session, over all of the job's objects."""

    # Required by the API schema, but VBR 13 leaves some out (seen for a File Backup job).
    processed_size: int | None = None
    read_size: int | None = None
    transferred_size: int | None = None


class _JobRetry(_ApiItem):
    is_enabled: bool | None = None
    retry_count: int | None = None


class _JobSchedule(_ApiItem):
    retry: _JobRetry | None = None


class _Job(_ApiItem):
    """An item of GET /api/v1/jobs."""

    id: str
    is_disabled: bool = False
    """Optional since REST API 1.3-rev2, which documents only `true` as disabled."""
    schedule: _JobSchedule | None = None


def _disabled_job_ids(client: VeeamClient) -> frozenset[str]:
    """The ids of the jobs that are disabled in Veeam.

    `status` in GET /api/v1/jobs/states is only "Disabled" for agent policies; a disabled
    agent backup or file backup job stays "Stopped". `isDisabled` in GET /api/v1/jobs is
    set for every job type.
    """
    return frozenset(
        job.id for job in _parse_items(_Job, client.get_all("/api/v1/jobs")) if job.is_disabled
    )


def fetch_backup_jobs(client: VeeamClient, name: str) -> Fetched:
    """GET /api/v1/jobs/states, one job per line, each with `isDisabled` added (see
    `_disabled_job_ids`)."""
    disabled_ids = _disabled_job_ids(client)
    return Fetched(
        own=f"<<<{name}:sep(0)>>>\n"
        + "".join(
            f"{json.dumps({**item, 'isDisabled': item.get('id') in disabled_ids})}\n"
            for item in client.get_all("/api/v1/jobs/states")
            if isinstance(item, dict)
        )
    )


class _JobState(_ApiItem):
    """An item of GET /api/v1/jobs/states."""

    id: str
    name: str
    status: str
    session_id: str | None = None
    session_progress: _SessionProgress | None = None


class _ServerInfo(_ApiItem):
    """GET /api/v1/serverInfo."""

    name: str


class _RestorePoint(_ApiItem):
    """An item of GET /api/v1/restorePoints."""

    backup_id: str
    parent_backup_id: str | None = None
    name: str
    # Required by the API schema, but only used for the name/platform fallback join, so a
    # missing value must not drop the restore point.
    platform_id: str | None = None
    creation_time: str
    type: str | None = None
    malware_status: str | None = None


class _BackupObject(_ApiItem):
    """An item of GET /api/v1/backupObjects and of GET /api/v1/backups/{backupId}/objects
    (both BackupObjectModel)."""

    id: str
    name: str | None = None
    platform_id: str | None = None
    # Required by the API schema, but only passed through, so a missing value must not drop
    # the object.
    platform_name: str | None = None
    type: str | None = None
    restore_points_count: int | None = None


_MALWARE_SEVERITY = {"Clean": 0, "Informative": 1, "Suspicious": 2, "Infected": 3}
_UNKNOWN_MALWARE_SEVERITY = len(_MALWARE_SEVERITY)


def _malware_severity(status: str) -> int:
    return _MALWARE_SEVERITY.get(status, _UNKNOWN_MALWARE_SEVERITY)


def _malware_rollup(points: Sequence[_RestorePoint]) -> str | None:
    """The worst malware status of all restore points. An unknown status counts as
    worst, so that it surfaces in the check. A missing status means the point was not
    scanned (Veeam does not scan file share backups) and is ignored."""
    return max(
        (point.malware_status for point in points if point.malware_status is not None),
        key=_malware_severity,
        default=None,
    )


def _newest(points: Sequence[_RestorePoint]) -> _RestorePoint | None:
    dated = [
        (epoch, point)
        for point in points
        if (epoch := parse_iso8601_epoch(point.creation_time)) is not None
    ]
    return max(dated, key=lambda item: item[0])[1] if dated else None


def _restore_point_object_id(
    point: _RestorePoint, candidates: Sequence[_BackupObject]
) -> str | None:
    """Picks which of a backup chain's object(s) a restore point belongs to.

    A chain with one object is unambiguous: take it directly, since the point's
    own `name` cannot be trusted to match the object's `name` (e.g. a Linux agent's
    point is named by IP, the object by hostname). A chain shared by several
    objects (e.g. a multi-folder File Backup job) has no such guarantee, but Veeam
    suffixes each such point's name with " Id: <n>"; stripping that back out of the
    point's name is what actually identifies which object it belongs to.
    """
    if len(candidates) == 1:
        return candidates[0].id
    base_name = point.name.rsplit(" Id: ", 1)[0]
    return next((obj.id for obj in candidates if obj.name == base_name), None)


def _total_count(backup_objects: Sequence[_BackupObject]) -> int | None:
    counts = [backup_object.restore_points_count for backup_object in backup_objects]
    ints = [count for count in counts if count is not None]
    return sum(ints) if len(ints) == len(counts) else None


def _load_cache[Entry](
    storage: Storage, key: str, cache_model: TypeAdapter[dict[str, Entry]]
) -> dict[str, Entry]:
    """The cache stored under `key`, or an empty one if it doesn't match `cache_model`,
    e.g. because an older version of the agent wrote it."""
    try:
        return cache_model.validate_json(storage.read(key, "{}"))
    except ValidationError as exc:
        _LOGGER.warning(
            "Discarding the cache %(key)r, which has an unexpected format: %(error)s",
            {"key": key, "error": exc},
        )
        return {}


def _write_cache[Entry](
    storage: Storage,
    key: str,
    cache_model: TypeAdapter[dict[str, Entry]],
    cache: dict[str, Entry],
) -> None:
    storage.write(key, cache_model.dump_json(cache).decode())


BACKUP_OBJECTS_STORAGE_KEY = "backup_objects"


class _CachedBackupObjects(BaseModel):
    session_id: str
    objects: list[_BackupObject]


_BACKUP_OBJECTS_CACHE = TypeAdapter(dict[str, _CachedBackupObjects])


def fetch_restore_points(limit: int = 500) -> FetchStrategy:
    """One record per backed up machine: its newest restore point and a malware rollup,
    piggybacked onto the machine's host.

    The host is the object's name in its backup chain
    (GET /api/v1/backups/{backupId}/objects), the identity `fetch_backups` uses too, or
    its name in GET /api/v1/backupObjects if the chain could not be resolved. Every chain
    (GET /api/v1/backups) is resolved, so that an object without restore points lands on
    the same host as the others. A machine backed up by several jobs has one backup
    object per job; they are merged on the host.

    Restore points reference their chain via `backupId`; a point whose chain could not
    be resolved is joined by name and platform instead, if possible. See `_restore_point_object_id` for how a point is
    attributed to one of several objects sharing a chain.

    A chain's objects only change when its job runs, so they are cached across runs and
    reused while the chain's job (`jobId` in GET /api/v1/backups) is still on the same
    session in GET /api/v1/jobs/states. Only a job whose `status` is "Stopped" counts, so
    a run in progress never caches or reuses an incomplete list. A chain without such a
    job is fetched every run.

    Veeam Agent jobs keep a separate per-machine chain for each computer, which
    GET /api/v1/backups does not list. Its job is found via the `parentBackupId` of its
    restore points: the job's own chain, which is listed.
    """

    def _fetch(client: VeeamClient, name: str) -> Fetched:
        backup_objects = _parse_items(_BackupObject, client.get_all("/api/v1/backupObjects", limit))
        restore_points = _parse_items(_RestorePoint, client.get_all("/api/v1/restorePoints", limit))
        backups = _parse_items(_Backup, client.get_all("/api/v1/backups", limit))
        jobs = _parse_items(_JobState, client.get_all("/api/v1/jobs/states"))

        backup_ids = {backup.id for backup in backups} | {
            point.backup_id for point in restore_points
        }
        job_id_by_backup_id = {
            backup.id: backup.job_id for backup in backups if backup.job_id is not None
        }
        job_id_by_backup_id |= {
            point.backup_id: job_id
            for point in restore_points
            if point.backup_id not in job_id_by_backup_id
            and point.parent_backup_id is not None
            and (job_id := job_id_by_backup_id.get(point.parent_backup_id)) is not None
        }
        finished_session_by_job_id = {
            job.id: job.session_id
            for job in jobs
            if job.status == "Stopped" and job.session_id is not None
        }

        old_cache = _load_cache(client.storage, BACKUP_OBJECTS_STORAGE_KEY, _BACKUP_OBJECTS_CACHE)
        new_cache: dict[str, _CachedBackupObjects] = {}
        objects_by_backup_id: dict[str, Sequence[_BackupObject]] = {}
        for backup_id in backup_ids:
            job_id = job_id_by_backup_id.get(backup_id)
            session_id = None if job_id is None else finished_session_by_job_id.get(job_id)
            if (cached := old_cache.get(backup_id)) is not None and cached.session_id == session_id:
                objects_by_backup_id[backup_id] = cached.objects
                new_cache[backup_id] = cached
                continue
            try:
                objects = client.get_all(f"/api/v1/backups/{backup_id}/objects", limit)
            except TerminateAgent as exc:
                if (
                    isinstance(exc.__cause__, VeeamApiError)
                    and exc.__cause__.status != HTTPStatus.UNAUTHORIZED
                ):
                    continue
                raise
            chain_objects = _parse_items(_BackupObject, objects)
            if len(chain_objects) != len(objects):
                # A partial list would attribute the skipped objects' restore points to the
                # others; leave the chain unresolved instead.
                continue
            objects_by_backup_id[backup_id] = chain_objects
            if session_id is not None:
                new_cache[backup_id] = _CachedBackupObjects(
                    session_id=session_id, objects=chain_objects
                )
        _write_cache(client.storage, BACKUP_OBJECTS_STORAGE_KEY, _BACKUP_OBJECTS_CACHE, new_cache)

        object_id_by_name_platform: dict[tuple[str, str], str] = {
            (obj.name, obj.platform_id): obj.id
            for obj in backup_objects
            if obj.name is not None and obj.platform_id is not None
        }

        points: dict[str, list[_RestorePoint]] = {}
        for point in restore_points:
            candidates = objects_by_backup_id.get(point.backup_id, [])
            object_id = _restore_point_object_id(point, candidates)
            if object_id is None and not candidates and point.platform_id is not None:
                # The chain's objects couldn't be resolved via id at all (lookup
                # failed or unsupported); fall back to the pre-id join, which
                # still works where the point's own name matches the object's.
                object_id = object_id_by_name_platform.get((point.name, point.platform_id))
            if object_id is not None:
                points.setdefault(object_id, []).append(point)

        host_by_object_id: dict[str, str] = {
            obj.id: obj.name
            for objects in objects_by_backup_id.values()
            for obj in objects
            if obj.name
        }
        machines: dict[str, list[_BackupObject]] = {}
        for backup_object in backup_objects:
            if host := host_by_object_id.get(backup_object.id, backup_object.name):
                machines.setdefault(host, []).append(backup_object)

        piggyback: dict[str, str] = {}
        for host, machine_objects in machines.items():
            machine_points = [point for obj in machine_objects for point in points.get(obj.id, [])]
            newest = _newest(machine_points)
            # The object holding the newest point, so that its type matches the point
            owner = next(
                (
                    obj
                    for obj in machine_objects
                    if any(p is newest for p in points.get(obj.id, []))
                ),
                machine_objects[0],
            )
            record = {
                "platformName": owner.platform_name,
                "type": owner.type,
                "restorePointsCount": _total_count(machine_objects),
                "lastRestorePoint": (
                    None
                    if newest is None
                    else {
                        "creationTime": newest.creation_time,
                        "type": newest.type,
                        "malwareStatus": newest.malware_status,
                    }
                ),
                "malwareStatus": _malware_rollup(machine_points),
            }
            piggyback[host] = f"<<<{name}:sep(0)>>>\n{json.dumps(record)}\n"
        return Fetched(piggyback=piggyback)

    return _fetch


type JobId = str
type SessionId = str
type ObjectName = str


@dataclass(frozen=True, kw_only=True)
class _JobSession:
    """The job a session is the current session of."""

    job_id: JobId
    job_name: str


def _job_sessions(
    jobs: Sequence[_JobState],
    disabled_ids: Container[str],
) -> dict[SessionId, _JobSession]:
    """Maps each job's current session to the job.

    Disabled jobs (`disabled_ids`) are excluded, like the old plug-in; a
    schedule-disabled job is still included.
    """
    return {
        job.session_id: _JobSession(job_id=job.id, job_name=job.name)
        for job in jobs
        if job.id not in disabled_ids and job.session_id is not None
    }


@dataclass(frozen=True, kw_only=True)
class _Task:
    """A backup task of GET /api/v1/sessions/{id}/taskSessions."""

    name: str
    creation_epoch: float
    state: str | None
    record: Mapping[str, object]
    """The task as the API returned it; this is what the section shows."""


def _parse_backup_tasks(items: Iterable[object]) -> list[_Task]:
    tasks: list[_Task] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(task_name := item.get("name"), str):
            continue
        if item.get("sessionType") != "BackupJob":
            continue
        created = item.get("creationTime")
        epoch = parse_iso8601_epoch(created) if isinstance(created, str) else None
        tasks.append(
            _Task(
                name=task_name,
                creation_epoch=float("-inf") if epoch is None else epoch,
                state=state if isinstance(state := item.get("state"), str) else None,
                record=item,
            )
        )
    return tasks


class _SessionResult(BaseModel):
    result: str
    message: str | None = None


class _SessionInfo(BaseModel):
    """The subset of SessionModel (GET /api/v1/sessions/{id}) we rely on."""

    model_config = ConfigDict(populate_by_name=True)

    state: str | None = None
    result: _SessionResult | None = None
    creation_time: str | None = Field(default=None, alias="creationTime")
    end_time: str | None = Field(default=None, alias="endTime")
    resource_id: str | None = Field(default=None, alias="resourceId")


@dataclass(frozen=True, kw_only=True)
class _JobObjects:
    names: list[ObjectName]
    job_name: str
    session: _SessionInfo
    """The job's current session; used for the single-object fallback in
    `fetch_backups`."""


def _is_skippable(exc: TerminateAgent, *, extra: Container[int] = ()) -> bool:
    """A failed per-job lookup that should just skip that job, not abort the agent."""
    return isinstance(exc.__cause__, VeeamApiError) and (
        exc.__cause__.status in (HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND)
        or exc.__cause__.status in extra
    )


JOB_OBJECT_NAMES_STORAGE_KEY = "job_object_names"


class _CachedJobCollection(BaseModel):
    session_id: str
    names: list[str]
    session: _SessionInfo


_JOB_OBJECT_NAMES_CACHE = TypeAdapter(dict[str, _CachedJobCollection])


def _resolve_job_object_names(
    client: VeeamClient, session_to_job: Mapping[SessionId, _JobSession]
) -> dict[JobId, _JobObjects]:
    """Maps job ID -> its current session's object name(s), via
    GET /api/v1/sessions/{sessionId} -> resourceId -> GET /api/v1/backups/{id}/objects.

    Iterates `session_to_job` (built by `_job_sessions`) rather than the
    raw job list, so disabled/malformed jobs are filtered in one place only.

    Same identity as /api/v1/restorePoints and the old plug-in (e.g.
    "ip-172-31-26-65"), unlike taskSessions' own `name` (e.g. the raw IP for the
    same object) — and resolvable even for jobs taskSessions never has a task for
    at all (Agent Backup).

    /api/v1/backups/{id}/objects 400s under rev0 for File Backup jobs; rev1 fixes
    it, and the negotiated version already prefers rev1 when available. A job
    whose session/objects lookup 404s/400s is left out.

    The result is cached per job, keyed by the job's own current `sessionId`: a job
    whose session hasn't changed since the last run reuses its cached names/session
    instead of repeating both requests. Only a session whose own `state` is
    "Stopped" is cached, though: an in-progress session's `state`/`result`/`endTime`
    still change in place under the same `sessionId`, so caching it would freeze a
    job's single-object session fallback (`_session_fallback_task`) on a stale
    in-progress snapshot until the job's next run. A job no longer present this run
    is simply dropped from the cache.
    """
    old_cache = _load_cache(client.storage, JOB_OBJECT_NAMES_STORAGE_KEY, _JOB_OBJECT_NAMES_CACHE)
    new_cache: dict[str, _CachedJobCollection] = {}
    objects_by_job: dict[JobId, _JobObjects] = {}
    for session_id, job in session_to_job.items():
        job_id, job_name = job.job_id, job.job_name
        cached_entry = old_cache.get(job_id)
        if cached_entry is not None and cached_entry.session_id == session_id:
            objects_by_job[job_id] = _JobObjects(
                names=cached_entry.names, job_name=job_name, session=cached_entry.session
            )
            new_cache[job_id] = cached_entry
            continue
        try:
            raw_session = client.get(f"/api/v1/sessions/{session_id}")
        except TerminateAgent as exc:
            if _is_skippable(exc):
                continue
            raise
        try:
            session_info = _SessionInfo.model_validate(raw_session)
        except ValidationError:
            continue
        if session_info.resource_id is None:
            continue
        try:
            objects = client.get_all(f"/api/v1/backups/{session_info.resource_id}/objects")
        except TerminateAgent as exc:
            if _is_skippable(exc):
                continue
            raise
        parsed_objects = _parse_items(_BackupObject, objects)
        if len(parsed_objects) != len(objects):
            # A partial list would attribute the skipped objects' tasks to the others.
            continue
        names = [obj.name for obj in parsed_objects if obj.name]
        if names:
            objects_by_job[job_id] = _JobObjects(
                names=names, job_name=job_name, session=session_info
            )
            if session_info.state == "Stopped":
                new_cache[job_id] = _CachedJobCollection(
                    session_id=session_id, names=names, session=session_info
                )
    _write_cache(client.storage, JOB_OBJECT_NAMES_STORAGE_KEY, _JOB_OBJECT_NAMES_CACHE, new_cache)
    return objects_by_job


def _session_tasks(client: VeeamClient, session_id: SessionId) -> list[_Task] | None:
    """None if the session's tasks could not be read."""
    try:
        items = client.get_all(
            f"/api/v1/sessions/{session_id}/taskSessions", extra_params="&typeFilter=Backup"
        )
    except TerminateAgent as exc:
        # The task sessions of an agent management session 500 ("The value of
        # enum ESessionType is not supported") instead of coming back empty.
        if _is_skippable(exc, extra=(HTTPStatus.INTERNAL_SERVER_ERROR,)):
            return None
        raise
    return _parse_backup_tasks(items)


SESSION_TASKS_STORAGE_KEY = "session_tasks"


class _CachedSessionTasks(BaseModel):
    session_id: SessionId
    tasks: list[Mapping[str, object]]


_SESSION_TASKS_CACHE = TypeAdapter(dict[str, _CachedSessionTasks])


def _cached_session_tasks(
    client: VeeamClient,
    cached: _CachedSessionTasks | None,
    session_id: SessionId,
    session_stopped: bool,
) -> tuple[list[_Task] | None, _CachedSessionTasks | None]:
    """The tasks of the job's current session, and the job's entry for the next cache.

    The tasks come from the `cached` entry while the job is still on its session, otherwise
    they are fetched. They are cached if the session and all its tasks have stopped. A
    session can already report "Stopped" while a task still changes in place, e.g. right
    after the job was stopped by hand; such a task is fetched again on the next run.
    """
    if cached is not None and cached.session_id == session_id:
        return _parse_backup_tasks(cached.tasks), cached
    tasks = _session_tasks(client, session_id)
    if tasks is None or not session_stopped or any(task.state != "Stopped" for task in tasks):
        return tasks, None
    return tasks, _CachedSessionTasks(session_id=session_id, tasks=[task.record for task in tasks])


def _newest_task_per_object(
    tasks: Iterable[_Task], resolved_names: Sequence[ObjectName]
) -> dict[ObjectName, _Task]:
    """A single-object job takes all its tasks; a multi-object job matches by name."""
    newest: dict[ObjectName, _Task] = {}
    for task in tasks:
        if len(resolved_names) == 1:
            object_name = resolved_names[0]
        elif task.name in resolved_names:
            object_name = task.name
        else:
            continue
        current = newest.get(object_name)
        # TODO: ties (identical creationTime) are broken arbitrarily, by whichever
        # task is encountered last. A real tiebreak would compare `usn` (an
        # increasing update sequence number) instead, e.g.:
        #     task.record.get("usn", -1) >= current.record.get("usn", -1)
        # left out for now since such collisions are assumed to be rare.
        if current is None or task.creation_epoch >= current.creation_epoch:
            newest[object_name] = task
    return newest


LAST_TASKS_STORAGE_KEY = "last_tasks"


class _CachedJobTasks(BaseModel):
    tasks: Mapping[ObjectName, Mapping[str, object]]
    """The newest finished task of each of the job's objects seen so far."""
    looked_back_in: SessionId | None = None
    """The job's current session when `_look_back` was last done."""


_LAST_TASKS_CACHE = TypeAdapter(dict[str, _CachedJobTasks])


def _merge_newest(
    older: Mapping[ObjectName, _Task], newer: Mapping[ObjectName, _Task]
) -> dict[ObjectName, _Task]:
    """The newer task of each object, `newer`'s on a tie."""
    merged = dict(newer)
    for object_name, task in older.items():
        if (other := merged.get(object_name)) is None or task.creation_epoch > other.creation_epoch:
            merged[object_name] = task
    return merged


LOOK_BACK_SESSIONS = 10
"""For a job whose retry settings are unknown."""
LOOK_BACK_MANUAL_RETRIES = 2
"""Retries started by hand, on top of the job's own."""


def _look_back_sessions(job: _Job) -> int:
    """Each retry session only holds the objects still failing, so the last full run
    is as many sessions back as there were retries. Sessions carry no retry marker
    to stop at, so this also bounds the requests for an object in none of them."""
    retry = job.schedule.retry if job.schedule else None
    if retry is None or retry.is_enabled is None:
        return LOOK_BACK_SESSIONS
    if not retry.is_enabled:
        return 0
    if retry.retry_count is None:
        return LOOK_BACK_SESSIONS
    return retry.retry_count + LOOK_BACK_MANUAL_RETRIES


class _SessionRef(_ApiItem):
    """An item of GET /api/v1/sessions."""

    id: SessionId


def _look_back(
    client: VeeamClient,
    job_id: JobId,
    current_session_id: SessionId,
    resolved_names: Sequence[ObjectName],
    object_names: Collection[ObjectName],
    sessions: int,
) -> dict[ObjectName, _Task]:
    """The newest task of each of `object_names` (some of the multi-object job's
    `resolved_names`) in the job's latest earlier sessions, at most `sessions` of
    them."""
    try:
        page = client.get(
            f"/api/v1/sessions?jobIdFilter={job_id}&typeFilter=BackupJob"
            f"&orderColumn=CreationTime&orderAsc=false&limit={sessions + 1}"
        )
    except TerminateAgent as exc:
        if _is_skippable(exc):
            return {}
        raise
    items = page.get("data") if isinstance(page, dict) else None
    earlier_session_ids = [
        session.id
        for session in _parse_items(_SessionRef, items if isinstance(items, list) else [])
        if session.id != current_session_id
    ]
    found: dict[ObjectName, _Task] = {}
    for session_id in earlier_session_ids[:sessions]:
        tasks = _newest_task_per_object(_session_tasks(client, session_id) or [], resolved_names)
        # Sessions come newest first, so an object's task found earlier is newer.
        found = {name: task for name, task in tasks.items() if name in object_names} | found
        if len(found) == len(object_names):
            break
    return found


def _format_dotnet_timespan(seconds: float) -> str:
    total_seconds = int(seconds)
    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    return (
        f"{days}.{hours:02d}:{minutes:02d}:{secs:02d}"
        if days
        else f"{hours:02d}:{minutes:02d}:{secs:02d}"
    )


def _session_fallback_task(
    session: _SessionInfo, job_name: str, session_progress: _SessionProgress | None
) -> Mapping[str, object]:
    """Builds a taskSessions-shaped record from a job's own session, for a
    single-object job taskSessions has no task for. With a single object, the job's
    `sessionProgress` sizes are that object's; its duration and rate cover the whole
    session rather than the object's processing, so they are left out."""
    duration = None
    if (
        session.creation_time is not None
        and session.end_time is not None
        and (created_epoch := parse_iso8601_epoch(session.creation_time)) is not None
        and (end_epoch := parse_iso8601_epoch(session.end_time)) is not None
    ):
        duration = _format_dotnet_timespan(end_epoch - created_epoch)
    return {
        "state": session.state,
        "result": session.result.model_dump(exclude_none=True) if session.result else None,
        "progress": ({} if duration is None else {"duration": duration})
        | (
            {}
            if session_progress is None
            else session_progress.model_dump(by_alias=True, exclude_none=True)
        ),
        "endTime": session.end_time,
        "jobName": job_name,
    }


def _backup_server_name(client: VeeamClient) -> str | None:
    """None where the user may not read /api/v1/serverInfo, e.g. with the Veeam Backup
    Viewer role: the name is only a detail, so the records are written without it."""
    try:
        return _ServerInfo.model_validate(client.get("/api/v1/serverInfo")).name
    except AccessDenied:
        return None


def fetch_backups(client: VeeamClient, name: str) -> Fetched:
    """One record per (job, object) pair: the newest task for that pairing,
    labelled with the job's name and ID and the backup server's name (`name` of
    /api/v1/serverInfo).

    Piggyback identity comes from `_resolve_job_object_names`, not a task's own
    `name` (the two disagree for some platforms, e.g. Agent Backup). A
    single-object job takes all its tasks unconditionally; a multi-object job
    matches by name instead, which only works where the two sides agree
    (confirmed for File Backup). A single-object job left with no task falls
    back to its own session (`_session_fallback_task`); a multi-object job in
    that case is just left without data.

    Only the tasks of each job's current session (from /api/v1/jobs/states) are
    fetched, via /api/v1/sessions/{id}/taskSessions, and only for jobs whose
    objects resolved. This costs one request per job however long ago it last ran;
    a time window over /api/v1/taskSessions would reach back to the least recently
    run job and pull everything since. A task session lookup that 400s/404s/500s
    leaves that job without tasks (a single-object job still falls back to its session).
    The tasks of a session whose own `state` is "Stopped" don't change any more, so
    they are cached per job, like the job's objects (`_resolve_job_object_names`), and
    a job still on that session makes no request.

    A session need not hold a task for every object of a multi-object job, e.g. a
    retry session only holds the objects it retried. So the newest finished task of
    each object is stored per job, and an object the current session leaves out
    keeps the one stored. A task still in progress isn't stored, as it changes in
    place. An object without a stored task (e.g. on the first run) takes its newest
    task from the job's latest earlier sessions (`_look_back`), once per current
    session. How many sessions back follows the job's retry settings
    (`_look_back_sessions`); a job without retries never looks back.

    /api/v1/jobs/states also lists jobs that aren't backup jobs, e.g. backup copy
    jobs, whose sessions hold tasks of their own `sessionType`. These are dropped
    client-side: `sessionTypeFilter=BackupJob` isn't used, as on VBR 13.0.3.63 it
    silently matches nothing even for matching records.
    """
    jobs = _parse_items(_JobState, client.get_all("/api/v1/jobs/states"))
    session_to_job = _job_sessions(jobs, _disabled_job_ids(client))
    progress_by_job_id = {
        job.id: job.session_progress for job in jobs if job.session_progress is not None
    }
    job_objects = _resolve_job_object_names(client, session_to_job)
    look_back_sessions = {
        job.id: _look_back_sessions(job)
        for job in _parse_items(_Job, client.get_all("/api/v1/jobs"))
    }

    records: dict[ObjectName, dict[JobId, Mapping[str, object]]] = {}
    old_last_tasks = _load_cache(client.storage, LAST_TASKS_STORAGE_KEY, _LAST_TASKS_CACHE)
    new_last_tasks: dict[JobId, _CachedJobTasks] = {}
    old_session_tasks = _load_cache(client.storage, SESSION_TASKS_STORAGE_KEY, _SESSION_TASKS_CACHE)
    new_session_tasks: dict[JobId, _CachedSessionTasks] = {}
    for session_id, job in session_to_job.items():
        if (job_objects_entry := job_objects.get(job.job_id)) is None:
            if (cached := old_last_tasks.get(job.job_id)) is not None:
                new_last_tasks[job.job_id] = cached
            if (cached_tasks := old_session_tasks.get(job.job_id)) is not None:
                new_session_tasks[job.job_id] = cached_tasks
            continue
        resolved_names = job_objects_entry.names
        session_tasks, session_tasks_entry = _cached_session_tasks(
            client,
            old_session_tasks.get(job.job_id),
            session_id,
            session_stopped=job_objects_entry.session.state == "Stopped",
        )
        if session_tasks_entry is not None:
            new_session_tasks[job.job_id] = session_tasks_entry
        tasks = _newest_task_per_object(session_tasks or [], resolved_names)
        if len(resolved_names) > 1:
            cached = old_last_tasks.get(job.job_id)
            stored = _newest_task_per_object(
                _parse_backup_tasks(cached.tasks.values() if cached else ()), resolved_names
            )
            finished = _merge_newest(
                stored, {name: task for name, task in tasks.items() if task.state == "Stopped"}
            )
            tasks = _merge_newest(stored, tasks)
            looked_back_in = cached.looked_back_in if cached else None
            missing = {name for name in resolved_names if name not in tasks}
            sessions = look_back_sessions.get(job.job_id, LOOK_BACK_SESSIONS)
            if missing and sessions and looked_back_in != session_id:
                found = _look_back(
                    client, job.job_id, session_id, resolved_names, missing, sessions
                )
                tasks |= found
                finished |= {name: task for name, task in found.items() if task.state == "Stopped"}
                looked_back_in = session_id
            new_last_tasks[job.job_id] = _CachedJobTasks(
                tasks={object_name: task.record for object_name, task in finished.items()},
                looked_back_in=looked_back_in,
            )
        for object_name, task in tasks.items():
            records.setdefault(object_name, {})[job.job_id] = {
                **task.record,
                "jobName": job.job_name,
            }

    _write_cache(client.storage, LAST_TASKS_STORAGE_KEY, _LAST_TASKS_CACHE, new_last_tasks)
    _write_cache(client.storage, SESSION_TASKS_STORAGE_KEY, _SESSION_TASKS_CACHE, new_session_tasks)

    # Single-object jobs whose session has no task at all (e.g. the
    # Linux/Windows Agent Backup gap) fall back to the job's own session: with only
    # one object, the job's result already *is* that object's result.
    for job_id, job_obj in job_objects.items():
        if len(job_obj.names) != 1 or job_obj.session.state is None:
            continue
        job_records = records.setdefault(job_obj.names[0], {})
        if job_id not in job_records:
            job_records[job_id] = _session_fallback_task(
                job_obj.session, job_obj.job_name, progress_by_job_id.get(job_id)
            )

    backup_server = _backup_server_name(client)
    return Fetched(
        piggyback={
            object_name: f"<<<{name}:sep(0)>>>\n"
            + "".join(
                f"{json.dumps({**record, 'jobId': job_id, 'backupServer': backup_server})}\n"
                for job_id, record in job_records.items()
            )
            for object_name, job_records in records.items()
        }
    )


def write_sections(client: VeeamClient, sections: Sequence[Section]) -> None:
    """Each piggyback host is written once, with the sections of all fetches for it.

    A section the user may not read is left out and reported as a warning, the other
    sections are still written.
    """
    piggyback: dict[str, list[str]] = {}
    messages = AgentMessages()
    for name, fetch in sections:
        try:
            fetched = fetch(client, name)
        except AccessDenied as exc:
            messages.add_warning(
                f"Could not create section '{name}': denied permission to endpoint {exc.endpoint}"
            )
            continue
        sys.stdout.write(fetched.own)
        for host, text in fetched.piggyback.items():
            piggyback.setdefault(host, []).append(text)
    for host, texts in piggyback.items():
        sys.stdout.write(f"<<<<{host}>>>>\n{''.join(texts)}<<<<>>>>\n")
    sys.stdout.write(messages.render())


SECTIONS: Sequence[Section] = (
    ("veeam_server_info", fetch_object("/api/v1/serverInfo")),
    ("veeam_license", fetch_object("/api/v1/license")),
    ("veeam_backup_jobs", fetch_backup_jobs),
    ("veeam_backups", fetch_backups),
    ("veeam_replicas", fetch_list("/api/v1/replicas")),
    ("veeam_protection_groups", fetch_list("/api/v1/agents/protectionGroups")),
    ("veeam_managed_servers", fetch_list("/api/v1/backupInfrastructure/managedServers")),
    ("veeam_wan_accelerators", fetch_list("/api/v1/backupInfrastructure/wanAccelerators")),
    ("veeam_config_backup", fetch_object("/api/v1/configBackup")),
    ("veeam_proxies", fetch_list("/api/v1/backupInfrastructure/proxies/states")),
    (
        "veeam_scaleout_repositories",
        fetch_list("/api/v1/backupInfrastructure/scaleOutRepositories"),
    ),
    ("veeam_restore_points", fetch_restore_points()),
    (
        "veeam_repositories",
        fetch_list("/api/v1/backupInfrastructure/repositories/states"),
    ),
)


def _parse_sections(value: str) -> list[str]:
    """Parse the `--sections` value: a comma-separated list of known section names."""
    known = {name for name, _ in SECTIONS}
    selected = value.split(",")
    if unknown := [name for name in selected if name not in known]:
        raise argparse.ArgumentTypeError(f"unknown section(s): {', '.join(unknown)}")
    return selected


@report_agent_crashes(AGENT, __version__)
def main(argv: Sequence[str] | None = None) -> int:
    args = parse_arguments(sys.argv[1:] if argv is None else argv)
    url = base_url(args.address, args.port)
    cert_server_name = None if args.disable_cert_verification else args.cert_server_name
    logging.basicConfig(level=logging.WARNING)
    if args.debug:
        _LOGGER.setLevel(logging.DEBUG)

    try:
        with create_session(url, cert_server_name) as session:
            api = VeeamApi(session, url, cert_server_name=cert_server_name, timeout=args.timeout)
            storage = Storage(AGENT, host=args.address)
            auth = VeeamAuth(
                api,
                secrets=ObfuscatedStorage(AGENT, host=args.address, obfuscator=Obfuscator()),
                user=args.user,
                password=resolve_secret_option(args, PASSWORD_OPTION),
            )
            auth.authenticate()
            wanted = set(args.sections)
            selected = [section for section in SECTIONS if section[0] in wanted]
            write_sections(VeeamClient(api, auth, storage), selected)
    except TerminateAgent as exc:
        if args.debug:
            raise
        sys.stderr.write(f"{exc}\n")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
