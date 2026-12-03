#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

"""Client for the Nutanix v4 API on Prism Central"""

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, UTC
from http import HTTPStatus
from http.cookiejar import DefaultCookiePolicy

import requests
from requests.auth import HTTPBasicAuth
from urllib3.exceptions import ReadTimeoutError
from urllib3.util.retry import Retry

from cmk.plugins.prism.special_agent.session import new_session
from cmk.plugins.prism.special_agent.v4_rate_limits import endpoint_of, RateLimits
from cmk.plugins.prism.special_agent.v4_versions import (
    ApiNamespace,
    NEWEST_VERSIONS,
    versioned_path,
)

LOGGER = logging.getLogger(__name__)

type JsonObject = Mapping[str, object]
type QueryParams = Mapping[str, str | int]

PAGE_LIMIT = 100
ATTEMPTS = 4
RETRY_AFTER_MAX = 5


class _RetryWithout429(Retry):
    """Retry retries a 429 with Retry-After even if it isn't in status_forcelist. A 429 is
    retried by PrismV4Client._send instead, so the other calls to the endpoint wait too."""

    RETRY_AFTER_STATUS_CODES = Retry.RETRY_AFTER_STATUS_CODES - {HTTPStatus.TOO_MANY_REQUESTS}


# Only status codes are retried, a timeout is not. Worst case per call: the timeout for each
# attempt plus 3 x 5 s waiting for the Retry-After of a 503. A 429 is retried by
# PrismV4Client._send.
RETRY = _RetryWithout429(
    total=ATTEMPTS - 1,
    connect=0,
    read=0,
    status_forcelist=(408, 503, 504),
    allowed_methods=("GET",),
    backoff_factor=0.5,
    backoff_max=4,
    retry_after_max=RETRY_AFTER_MAX,
)


class PrismV4Error(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        # The HTTP status, if Prism Central answered with an error
        self.status = status


def _as_object(value: object, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise PrismV4Error(f"{what}: expected a JSON object, got {type(value).__name__}")
    return value


def _entities(body: JsonObject, path: str) -> list[JsonObject]:
    data = body.get("data")
    if data is None:
        return []
    if not isinstance(data, list):
        raise PrismV4Error(f"{path}: expected a list in 'data', got {type(data).__name__}")
    return [_as_object(entry, path) for entry in data]


def _metadata(body: JsonObject) -> JsonObject:
    return metadata if isinstance(metadata := body.get("metadata"), dict) else {}


def _has_next_page(body: JsonObject) -> bool:
    links = _metadata(body).get("links")
    return isinstance(links, list) and any(
        isinstance(link, dict) and link.get("rel") == "next" for link in links
    )


def _total_available(body: JsonObject) -> int | None:
    total = _metadata(body).get("totalAvailableResults")
    return total if isinstance(total, int) else None


def _messages(error: object) -> str:
    """The texts of an AppMessage list or of a SchemaValidationError"""
    if isinstance(error, dict):
        error = error.get("validationErrorMessages") or [error]
    if not isinstance(error, list):
        return ""
    return "; ".join(
        message
        for item in error
        if isinstance(item, dict) and isinstance(message := item.get("message"), str)
    )


def _error_response(body: object) -> str | None:
    """Prism Central answers errors with an ErrorResponse in `data`"""
    if not isinstance(body, dict) or not isinstance(data := body.get("data"), dict):
        return None
    if "error" not in data:
        return None
    return _messages(data["error"]) or "no details"


def _has_error_flag(body: JsonObject) -> bool:
    flags = _metadata(body).get("flags")
    return isinstance(flags, list) and any(
        isinstance(flag, dict) and flag.get("name") == "hasError" and flag.get("value") is True
        for flag in flags
    )


def _json(response: requests.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return None


def _http_error(response: requests.Response) -> str:
    body = _json(response)
    # A rejected login comes as {"message": ...} instead of an ErrorResponse
    plain = body.get("message") if isinstance(body, dict) else None
    detail = _error_response(body) or (plain if isinstance(plain, str) else response.reason)
    return f"HTTP {response.status_code} {detail}"


def _describe(error: requests.exceptions.RequestException) -> str:
    match error:
        case requests.exceptions.Timeout():
            return "timed out"
        case requests.exceptions.SSLError():
            return "TLS handshake failed"
        # requests wraps a timeout while reading the body as a ConnectionError
        case requests.exceptions.ConnectionError(args=(ReadTimeoutError(), *_)):
            return "timed out"
        case requests.exceptions.ConnectionError():
            return "connection failed"
        case requests.exceptions.RetryError():
            reason = getattr(error.args[0], "reason", None) if error.args else None
            return f"gave up after {ATTEMPTS} attempts ({reason or 'retries exhausted'})"
        case _:
            return type(error).__name__


def _retry_after(response: requests.Response) -> float | None:
    """Retry-After in seconds, capped like the retries of RETRY"""
    try:
        seconds = float(response.headers["Retry-After"])
    except KeyError, ValueError:
        return None
    return min(max(seconds, 0.0), RETRY_AFTER_MAX)


def _iso(timestamp: datetime) -> str:
    return timestamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _with_stats_timestamp(select: Sequence[str]) -> Sequence[str]:
    """vmm stats tuples only carry their timestamp if it is selected"""
    if any(field.startswith("stats/") for field in select) and "stats/timestamp" not in select:
        return [*select, "stats/timestamp"]
    return select


class PrismV4Client:
    """Owns everything about talking to the API: session, retries, rate limits and paging.
    All failures are raised as PrismV4Error.

    Paths name the namespace but not the version (clustermgmt/config/clusters), the client
    calls the namespace's version of api_versions."""

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        cert_check: bool | str,
        timeout: int,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        rate_limits: RateLimits | None = None,
        # The clock of the rate limits
        clock: Callable[[], float] = time.monotonic,
        api_versions: Mapping[ApiNamespace, str] = NEWEST_VERSIONS,
    ) -> None:
        self._session = new_session(base_url, cert_check, RETRY)
        # HostnameValidationAdapter overrides the Host header, so the session's cookie jar
        # files the cookies under the certificate name and never sends them back. The
        # client keeps them itself.
        self._session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        self._cookies: dict[str, str] = {}
        self._basic_auth = HTTPBasicAuth(username, password)
        self._auth_lock = threading.Lock()
        self._verify = cert_check is not False
        self._base_url = base_url
        self._timeout = timeout
        self._now = now
        self._clock = clock
        self._rate_limits = RateLimits(clock=clock) if rate_limits is None else rate_limits
        self._api_versions = dict(api_versions)

    def use_versions(self, api_versions: Mapping[ApiNamespace, str]) -> None:
        """Call before the fetchers run, the client doesn't guard the versions against them"""
        self._api_versions = dict(api_versions)

    def called_path(self, path: str) -> str:
        """The path with the version the client calls, as messages name it"""
        return versioned_path(path, self._api_versions)

    def has_version(self, path: str, version: str) -> bool:
        """Whether Prism Central offers this version of the path's namespace, asked for one
        entity of the path. Forbidden counts as offered: the account may not read it in any
        version. A rejected login raises, any other client error counts as not offered. An
        outage (a server error or a lasting rate limit) raises, so that it isn't taken for a
        version Prism Central lacks."""
        called = versioned_path(path, {ApiNamespace(path.split("/", 1)[0]): version})
        try:
            response = self._authenticated_get(f"{self._base_url}/api/{called}", {"$limit": 1})
        except requests.exceptions.RequestException as e:
            raise PrismV4Error(f"{called}: {_describe(e)}") from e
        if response.ok or response.status_code == HTTPStatus.FORBIDDEN:
            return True
        if response.status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.TOO_MANY_REQUESTS) or (
            response.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR
        ):
            raise PrismV4Error(f"{called}: {_http_error(response)}", response.status_code)
        return False

    def get(self, path: str, params: QueryParams | None = None) -> JsonObject:
        called = self.called_path(path)
        try:
            response = self._authenticated_get(f"{self._base_url}/api/{called}", params)
        except requests.exceptions.RequestException as e:
            LOGGER.debug("%(path)s failed", {"path": called}, exc_info=True)
            raise PrismV4Error(f"{called}: {_describe(e)}") from e
        if not response.ok:
            raise PrismV4Error(f"{called}: {_http_error(response)}", response.status_code)
        if (remaining := response.headers.get("x-ratelimit-remaining")) is not None:
            LOGGER.debug("rate limit remaining: %(remaining)s", {"remaining": remaining})
        body = _as_object(_json(response), called)
        if (error := _error_response(body)) is not None or _has_error_flag(body):
            raise PrismV4Error(f"{called}: Prism Central reports an error: {error or 'no details'}")
        return body

    def _authenticated_get(self, url: str, params: QueryParams | None) -> requests.Response:
        """Basic auth only until Prism Central hands out session cookies, then the cookies
        alone; expired cookies are renewed once."""
        with self._auth_lock:
            cookies = dict(self._cookies)
        response = self._send(url, params, cookies)
        if response.status_code == HTTPStatus.UNAUTHORIZED and cookies:
            with self._auth_lock:
                if self._cookies == cookies:
                    self._cookies = {}
                cookies = dict(self._cookies)
            response = self._send(url, params, cookies)
        if response.cookies:
            with self._auth_lock:
                self._cookies.update(
                    {cookie.name: cookie.value or "" for cookie in response.cookies}
                )
        return response

    def _send(
        self, url: str, params: QueryParams | None, cookies: Mapping[str, str]
    ) -> requests.Response:
        endpoint = endpoint_of(url)
        if not self._rate_limits.acquire(endpoint, self._clock() + self._timeout):
            raise PrismV4Error("the rate limit would hold the call longer than the timeout")
        response = self._send_once(endpoint, url, params, cookies)
        for _ in range(ATTEMPTS - 1):
            if response.status_code != HTTPStatus.TOO_MANY_REQUESTS:
                break
            self._rate_limits.back_off(endpoint, _retry_after(response))
            if not self._rate_limits.acquire(endpoint, self._clock() + self._timeout):
                # The refusal tells more than the timeout it would overrun
                break
            response = self._send_once(endpoint, url, params, cookies)
        return response

    def _send_once(
        self, endpoint: str, url: str, params: QueryParams | None, cookies: Mapping[str, str]
    ) -> requests.Response:
        """Send a call acquired from the rate limits"""
        response: requests.Response | None = None
        try:
            response = self._session.get(
                url,
                params=params,
                auth=None if cookies else self._basic_auth,
                headers={"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())}
                if cookies
                else None,
                timeout=self._timeout,
                # Pass `verify` explicitly, otherwise REQUESTS_CA_BUNDLE would override it.
                verify=self._verify,
            )
        finally:
            # Whatever went wrong, the calls waiting for this one must not wait forever
            if response is None:
                self._rate_limits.release(endpoint)
        self._rate_limits.update(endpoint, response.headers, response.ok)
        return response

    def list_all(self, path: str, params: QueryParams | None = None) -> list[JsonObject]:
        """Follow the pages of a list call as long as the API links a next one, the page isn't
        empty and the total isn't reached"""
        entities: list[JsonObject] = []
        page = 0
        while True:
            body = self.get(path, {**(params or {}), "$page": page, "$limit": PAGE_LIMIT})
            page_entities = _entities(body, self.called_path(path))
            entities.extend(page_entities)
            # The vmm stats lists link pages of 50 whatever $limit asks for, so their next
            # links go on past the last entity
            total = _total_available(body)
            if (
                not page_entities
                or not _has_next_page(body)
                or (total is not None and len(entities) >= total)
            ):
                return entities
            page += 1

    def _stats_params(
        self,
        window: timedelta,
        sampling_interval: timedelta,
        stat_type: str,
        select: Sequence[str],
    ) -> QueryParams:
        end = self._now()
        params: dict[str, str | int] = {
            "$startTime": _iso(end - window),
            "$endTime": _iso(end),
            "$samplingInterval": int(sampling_interval.total_seconds()),
            "$statType": stat_type,
        }
        if select:
            params["$select"] = ",".join(_with_stats_timestamp(select))
        return params

    def entity_stats(
        self,
        path: str,
        *,
        window: timedelta,
        sampling_interval: timedelta,
        stat_type: str = "LAST",
        select: Sequence[str] = (),
    ) -> JsonObject:
        """The raw stats of one entity, as time series

        The parse function picks the samples it needs. Fetchers must stay stateless: ask for
        a window and an aggregation (stat_type) that cover the check interval instead of
        remembering the last run.
        """
        body = self.get(path, self._stats_params(window, sampling_interval, stat_type, select))
        return _as_object(body.get("data", {}), self.called_path(path))

    def list_stats(
        self,
        path: str,
        *,
        window: timedelta,
        sampling_interval: timedelta,
        stat_type: str = "LAST",
        select: Sequence[str] = (),
    ) -> list[JsonObject]:
        """The raw stats of all entities of a list call, e.g. vmm/ahv/stats/vms"""
        return self.list_all(path, self._stats_params(window, sampling_interval, stat_type, select))
