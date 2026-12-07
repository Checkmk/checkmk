#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

"""This module defines various classes and functions for handling REST API requests in Checkmk.

It includes clients for different API domains, providing methods to perform create, read, update,
delete operations and other actions.
"""

import abc
import base64
import dataclasses
import datetime
import json
import pprint
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any, cast, ClassVar, Literal, NoReturn, NotRequired, override, Self, TypedDict

from cmk.ccc import version
from cmk.crash import make_crash_report_base_path
from cmk.gui.graphing import GraphConsolidationFunction
from cmk.gui.http import HTTPMethod
from cmk.gui.openapi.endpoints.configuration_entity._common import to_domain_type
from cmk.gui.openapi.endpoints.contact_group_config.common import APIInventoryPaths
from cmk.gui.openapi.framework import APIVersion
from cmk.gui.openapi.restful_objects.type_defs import DomainType
from cmk.gui.rest_api_types.notifications_rule_types import APINotificationRule
from cmk.gui.rest_api_types.site_connection import SiteConfig
from cmk.gui.type_defs import DismissableWarning
from cmk.shared_typing.configuration_entity import ConfigEntityType
from cmk.utils import paths

JSON = int | str | bool | list[Any] | dict[str, Any] | None
JSON_HEADERS = {"Accept": "application/json", "Content-Type": "application/json"}
IF_MATCH_HEADER_OPTIONS = Literal["valid_etag", "invalid_etag", "star"] | None

type WidgetComputeAction = Literal[
    "compute-stats",
    "compute-top-list",
    "compute-barplot",
    "compute-gauge",
    "compute-alert-overview",
    "compute-timeline",
    "compute-timeline-count",
    "compute-inventory",
    "compute-site-overview",
    "compute-state",
    "compute-state-summary",
    "compute-single-metric",
    "compute-monitoring-table",
    "compute-graph-links",
]


def _only_set_keys(body: dict[str, Any | None]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


def set_if_match_header(
    if_match: IF_MATCH_HEADER_OPTIONS,
) -> Mapping[str, str] | None:
    match if_match:
        case "star":
            return {"If-Match": "*"}
        case "invalid_etag":
            return {"If-Match": "asdf"}
        case _:
            return None


def _if_match_header(if_match: IF_MATCH_HEADER_OPTIONS | str) -> Mapping[str, str] | None:
    """Like set_if_match_header, but a value that is not a known keyword (and not None)
    is sent verbatim as the If-Match header, e.g. a concrete (possibly stale) ETag."""
    match if_match:
        case None | "valid_etag":
            return None
        case "star" | "invalid_etag":
            return set_if_match_header(if_match)
        case _:
            return {"If-Match": if_match}


@dataclasses.dataclass(frozen=True)
class Response:
    status_code: int
    body: bytes | None
    headers: Mapping[str, str]  # TODO: Use werkzeug.datastructures.Headers?

    def assert_status_code(self, status_code: HTTPStatus) -> Response:
        if self.status_code != status_code:
            raise AssertionError(
                f"Expected status code {status_code}, got {self.status_code}. "
                f"Body: {self.body.decode('utf-8', errors='replace') if self.body else None}"
            )
        return self

    @property
    def json(self) -> Any:
        assert self.body is not None
        return json.loads(self.body.decode("utf-8"))

    def assert_rest_api_crash(self) -> Self:
        """Assert that the response is a REST API crash report. Then delete the underlying file."""
        self.assert_status_code(HTTPStatus.INTERNAL_SERVER_ERROR)
        assert_and_delete_rest_crash_report(self.json["ext"]["id"])
        return self


def assert_and_delete_rest_crash_report(crash_id: str) -> None:
    """Assert that the REST API crash report with the given ID exists and delete it."""
    crash_file = make_crash_report_base_path(paths.omd_root) / "rest_api" / crash_id / "crash.info"
    if not crash_file.exists():
        raise AssertionError(f"No REST API crash report {crash_id!r} at {crash_file}")
    crash_file.unlink()


class RestApiRequestException(Exception):
    def __init__(
        self,
        url: str,
        method: str,
        body: Any | None = None,
        headers: Mapping[str, str] | None = None,
        query_params: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(url, method, body, headers)
        self.url = url
        self.query_params = query_params
        self.method = method
        self.body = body
        self.headers = headers

    @override
    def __str__(self) -> str:
        return pprint.pformat(
            {
                "request": {
                    "method": self.method,
                    "url": self.url,
                    "query_params": self.query_params,
                    "body": self.body,
                    "headers": self.headers,
                },
            },
            compact=True,
        )


class RestApiException(Exception):
    def __init__(
        self,
        url: str,
        method: str,
        body: Any,
        headers: Mapping[str, str],
        response: Response,
        query_params: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(url, method, body, headers, response)
        self.url = url
        self.query_params = query_params
        self.method = method
        self.body = body
        self.headers = headers
        self.response = response

    @override
    def __str__(self) -> str:
        try:
            formatted_body = json.loads(cast(bytes, self.response.body))
        except ValueError, TypeError:
            formatted_body = self.response.body

        return pprint.pformat(
            {
                "request": {
                    "method": self.method,
                    "url": self.url,
                    "query_params": self.query_params,
                    "body": self.body,
                    "headers": self.headers,
                },
                "response": {
                    "status": self.response.status_code,
                    "body": formatted_body,
                    "headers": self.response.headers,
                },
            },
            compact=True,
        )


def get_link(resp: dict[str, Any], rel: str) -> Mapping[str, Any]:
    """Return the first instance of 'link' corresponding to pattern 'rel'.

    Searches recursively within the dictionary.
    """
    for key, value in resp.items():
        if key == "members" and value.get("memberType", "") != "action":
            continue
        if key == "links" and isinstance(value, list):
            for link in value:
                if link.get("rel", "").startswith(rel):
                    return link  # type: ignore[no-any-return]
        elif isinstance(value, dict):
            try:
                return get_link(value, rel)
            except KeyError:
                continue
    raise KeyError(f"No 'link' found corresponding to 'rel' pattern: '{rel}'!")


def expand_rel(rel: str) -> str:
    if rel.startswith(".../"):
        rel = rel.replace(".../", "urn:org.restfulobjects:rels/")
    if rel.startswith("cmk/"):
        rel = rel.replace("cmk/", "urn:com.checkmk:rels/")
    return rel


class RequestHandler(abc.ABC):
    """A class representing a way to do HTTP Requests."""

    @abc.abstractmethod
    def set_credentials(self, username: str, password: str) -> None: ...

    @abc.abstractmethod
    def request(
        self,
        method: HTTPMethod,
        url: str,
        query_params: Mapping[str, Any] | None = None,
        body: str | None = None,
        headers: Mapping[str, str] | None = None,
        follow_redirects: bool = False,
    ) -> Response: ...


# types used in RestApiClient
class TimeRange(TypedDict):
    start: str
    end: str


class RuleProperties(TypedDict, total=False):
    description: str
    comment: str
    documentation_url: str
    disabled: bool


def default_rule_properties() -> RuleProperties:
    return {"disabled": False}


class StringMatcher(TypedDict, total=False):
    match_on: list[str]
    operator: Literal["one_of", "none_of"]


class AnyItem(TypedDict):
    match: Literal["any"]


class ExactItem(TypedDict):
    match: Literal["exact"]
    value: str


class ServiceIdentity(TypedDict):
    check_plugin_name: str
    item: AnyItem | ExactItem


class ServiceIdentityMatcher(TypedDict, total=False):
    match_on: list[ServiceIdentity]
    operator: Literal["one_of", "none_of"]


class HostTagMatcher(TypedDict):
    key: str
    operator: Literal["is", "is_not", "none_of", "one_if"]
    value: str


class LabelMatcher(TypedDict):
    key: str
    operator: Literal["is", "is_not"]
    value: str


class LabelCondition(TypedDict):
    operator: Literal["and", "or", "not"]
    label: str


class LabelGroupCondition(TypedDict):
    operator: NotRequired[Literal["and", "or", "not"]]
    label_group: list[LabelCondition]


class RuleConditions(TypedDict, total=False):
    host_name: StringMatcher
    host_tags: list[HostTagMatcher]
    host_label_groups: list[LabelGroupCondition]
    service_label_groups: list[LabelGroupCondition]
    host_labels: list[LabelMatcher]
    service_labels: list[LabelMatcher]
    service_description: StringMatcher
    service_id: ServiceIdentityMatcher


class RestApiClient:
    """API Client for the REST API.

    This class offers convenient methods for accessing the REST API.
    Not that this is (as of now) not intended to be able to handle all endpoints the REST API provides,
    instead it makes assumptions in the name of usability that hold true for almost all the API.
    Also, as of now this is far away from being a complete wrapper for the API, so please add
    functions as you need them.

    The general pattern for adding functions for an endpoint is:
    * inline all path params as function parameters
    * inline the top level keys of the request body as function parameters
    * inline all query parameters as function parameters
    * add the following arg: `expect_ok: bool = True`
    * call and return `self.request()` with the following args:
      * `url` should be the url of the endpoint with all path parameters filled in
      * `body` should be a dict with all the keys you inlined in to the function signature
      * `query_params` should be a dict with all the query parameters you inlined into the function signature
      * `expect_ok` should be passed on from the function signature
    * if the endpoint needs an etag, get it and pass it as a header to `self.request()` (see `edit_host`)

    A good example to start from would be the `create_host` method of this class.

    Please feel free to shuffle or convert function arguments if you believe it will increase the usability of the client.
    """

    default_version: ClassVar[APIVersion] = APIVersion.V1

    def __init__(self, request_handler: RequestHandler, url_prefix: str):
        self.request_handler = request_handler
        self._url_prefix = url_prefix

    def set_credentials(self, username: str, password: str) -> None:
        self.request_handler.set_credentials(username, password)

    # This is public for quick debugging sessions
    def request(
        self,
        method: HTTPMethod,
        url: str,
        *,
        body: JSON | None = None,
        query_params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
        follow_redirects: bool = True,
        url_is_complete: bool = False,
        use_default_headers: bool = True,
        redirect_timeout_seconds: int = 60,
        api_version: APIVersion | None = None,
    ) -> Response:
        default_headers: Mapping[str, str] = {
            **(JSON_HEADERS if use_default_headers else {}),
            **({} if headers is None else headers),
        }

        if not url_is_complete:
            url = f"{self._url_prefix}/{(api_version or self.default_version).value}{url}"

        req_body = None if body is None else json.dumps(body)
        resp = self.request_handler.request(
            method=method,
            url=url,
            query_params=query_params,
            body=req_body,
            headers=default_headers,
            follow_redirects=False,  # we handle redirects ourselves
        )
        if follow_redirects:
            end = time.time() + redirect_timeout_seconds
            while 300 <= resp.status_code < 400:
                if time.time() > end:
                    raise TimeoutError("Redirect timeout reached")

                if resp.status_code == HTTPStatus.SEE_OTHER:
                    # 303 See Other: we should explicitly use GET for the redirect
                    # other redirect codes should reuse the method of the original request
                    method = "get"
                    req_body = None

                resp = self.request_handler.request(
                    method=method,
                    url=self._get_redirect_url(resp.headers["Location"]),
                    query_params=query_params,
                    body=req_body,
                    headers=default_headers,
                    follow_redirects=False,
                )

        if expect_ok and resp.status_code >= 400:
            raise RestApiException(
                url, method, body, default_headers, resp, query_params=query_params
            )
        return resp

    def _get_redirect_url(self, location_header: str) -> str:
        prefix = urllib.parse.urlparse(self._url_prefix)
        location = urllib.parse.urlparse(location_header)
        return urllib.parse.urlunparse(
            (
                location.scheme or prefix.scheme,
                location.netloc or prefix.netloc,
                location.path,
                location.params,
                location.query,
                location.fragment,
            )
        )

    def follow_link(
        self,
        links: dict[str, Any],
        relation: str,
        extra_params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        params = extra_params or {}
        body = {}
        link = get_link(links, expand_rel(relation))
        if "body_params" in link and link["body_params"]:
            assert isinstance(link["body_params"], dict)  # for mypy
            body.update(link["body_params"])
        body.update(params)
        kwargs = {
            "method": link["method"],
            "url": link["href"],
            "body": body,
            "headers": headers,
        }
        if not body:
            del kwargs["body"]
        return self.request(**kwargs, url_is_complete=True, expect_ok=expect_ok)

    def get_graph(
        self,
        host_name: str,
        service_description: str,
        type_: Literal["single_metric", "graph"],
        time_range: TimeRange,
        reduce: GraphConsolidationFunction,
        graph_or_metric_id: str,
        site: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = {
            "host_name": host_name,
            "service_description": service_description,
            "type": type_,
            "time_range": time_range,
            "reduce": reduce,
        }
        if type_ == "graph":
            body["graph_id"] = graph_or_metric_id
        if type_ == "single_metric":
            body["metric_id"] = graph_or_metric_id

        if site is not None:
            body["site"] = site

        return self.request(
            "post",
            url="/domain-types/metric/actions/get/invoke",
            body=body,
            expect_ok=expect_ok,
        )


class LicensingClient(RestApiClient):
    domain: DomainType = "licensing"

    def call_online_verification(self, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/verify/invoke",
            expect_ok=expect_ok,
        )

    def call_configure_licensing_settings(
        self, settings: Mapping[str, str | Mapping[str, str]], expect_ok: bool = True
    ) -> Response:
        body = {"settings": settings} if settings else {}
        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/configure/invoke",
            body=body,
            expect_ok=expect_ok,
        )

    def call_download_license_request(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url="/domain-types/license_request/actions/download/invoke",
            expect_ok=expect_ok,
        )

    def call_download_license_usage(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url="/domain-types/license_usage/actions/download/invoke",
            headers={"Accept": "application/x-tgz"},
            expect_ok=expect_ok,
        )

    def call_verify_offline(
        self, verification_response: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/license_response/actions/upload/invoke",
            body=verification_response,
            expect_ok=expect_ok,
        )


class ActivateChangesClient(RestApiClient):
    domain: DomainType = "activation_run"

    def get_activation(self, activation_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{activation_id}",
            expect_ok=expect_ok,
        )

    def get_running_activations(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/running",
            expect_ok=expect_ok,
        )

    def activate_changes(
        self,
        sites: list[str] | None = None,
        redirect: bool = False,
        force_foreign_changes: bool = False,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        if sites is None:
            sites = []
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/activate-changes/invoke",
            body={
                "redirect": redirect,
                "sites": sites,
                "force_foreign_changes": force_foreign_changes,
            },
            headers=self._set_etag_header(etag),
            expect_ok=expect_ok,
        )

    def call_activate_changes_and_wait_for_completion(
        self,
        sites: list[str] | None = None,
        force_foreign_changes: bool = False,
        timeout_seconds: int = 60,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response | NoReturn:
        if sites is None:
            sites = []
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/activate-changes/invoke",
            body={
                "redirect": True,
                "sites": sites,
                "force_foreign_changes": force_foreign_changes,
            },
            expect_ok=True,
            headers=self._set_etag_header(etag),
            follow_redirects=True,
            redirect_timeout_seconds=timeout_seconds,
        )

    def list_pending_changes(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/pending_changes",
            expect_ok=expect_ok,
        )

    def _set_etag_header(self, etag: IF_MATCH_HEADER_OPTIONS) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.list_pending_changes().headers["ETag"]}
        return set_if_match_header(etag)


def _users_to_delete(new_owners: Mapping[str, str | None]) -> dict[str, object]:
    return {
        "users": [
            {"username": username, "new_owner": new_owner}
            for username, new_owner in new_owners.items()
        ]
    }


class UserClient(RestApiClient):
    domain: DomainType = "user_config"

    def trigger_user_sync(
        self,
        expect_ok: bool = True,
        follow_redirects: bool = False,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/sync/invoke",
            expect_ok=expect_ok,
            follow_redirects=follow_redirects,
            api_version=APIVersion.UNSTABLE,
        )

    def create(
        self,
        *,
        username: str,
        fullname: str,
        customer: str | None = None,
        authorized_sites: Sequence[str] | None = None,
        contactgroups: Sequence[str] | None = None,
        auth_option: dict[str, Any] | None = None,
        roles: list[str] | None = None,
        idle_timeout: dict[str, Any] | None = None,
        interface_options: dict[str, Any] | None = None,
        disable_notifications: dict[str, Any] | None = None,
        disable_login: bool | None = None,
        pager_address: str | None = None,
        language: str | None = None,
        temperature_unit: str | None = None,
        contact_options: dict[str, Any] | None = None,
        start_url: str | None = None,
        extra: dict[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        if extra is None:
            extra = {}

        body: dict[str, Any] = {
            k: v
            for k, v in {
                **extra,
                "username": username,
                "fullname": fullname,
                "authorized_sites": authorized_sites,
                "contactgroups": contactgroups,
                "auth_option": auth_option,
                "roles": roles,
                "customer": customer,
                "idle_timeout": idle_timeout,
                "interface_options": interface_options,
                "disable_notifications": disable_notifications,
                "disable_login": disable_login,
                "pager_address": pager_address,
                "language": language,
                "temperature_unit": temperature_unit,
                "contact_options": contact_options,
                "start_url": start_url,
            }.items()
            if v is not None
        }

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(
        self,
        username: str | None = None,
        url: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        url_is_complete = False
        actual_url = ""

        if username is not None:
            url_is_complete = False
            actual_url = f"/objects/{self.domain}/{username}"

        elif url is not None:
            url_is_complete = True
            actual_url = url

        else:
            raise ValueError("Must specify username or url parameter")

        return self.request(
            "get",
            url=actual_url,
            url_is_complete=url_is_complete,
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        *,
        username: str,
        fullname: str | None = None,
        customer: str | None = None,
        contactgroups: list[str] | None = None,
        authorized_sites: Sequence[str] | None = None,
        idle_timeout: dict[str, Any] | None = None,
        interface_options: dict[str, Any] | None = None,
        auth_option: dict[str, Any] | None = None,
        disable_notifications: dict[str, bool] | None = None,
        disable_login: bool | None = None,
        contact_options: dict[str, Any] | None = None,
        pager_address: str | None = None,
        language: str | None = None,
        temperature_unit: str | None = None,
        extra: dict[str, Any] | None = None,
        roles: list[str] | None = None,
        start_url: str | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        if extra is None:
            extra = {}

        body: dict[str, Any] = {
            k: v
            for k, v in {
                **extra,
                "fullname": fullname,
                "contactgroups": contactgroups,
                "authorized_sites": authorized_sites,
                "idle_timeout": idle_timeout,
                "customer": customer,
                "roles": roles,
                "interface_options": interface_options,
                "auth_option": auth_option,
                "disable_notifications": disable_notifications,
                "contact_options": contact_options,
                "disable_login": disable_login,
                "pager_address": pager_address,
                "language": language,
                "temperature_unit": temperature_unit,
                "start_url": start_url,
            }.items()
            if v is not None
        }

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{username}",
            body=body,
            headers=self._set_etag_header(username, etag),
            expect_ok=expect_ok,
        )

    def delete(
        self,
        username: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
        new_owner: str | None = None,
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{username}",
            query_params=None if new_owner is None else {"new_owner": new_owner},
            expect_ok=expect_ok,
            headers=self._set_etag_header(username, etag),
        )

    def bulk_delete(self, new_owners: Mapping[str, str | None], expect_ok: bool = True) -> Response:
        """Delete the users given as keys, handing their elements over to the values."""
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/bulk-delete/invoke",
            body=_users_to_delete(new_owners),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def preview_bulk_delete(
        self, new_owners: Mapping[str, str], expect_ok: bool = True
    ) -> Response:
        """Show how deleting the users given as keys would hand their elements to the values."""
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/preview-bulk-delete/invoke",
            body=_users_to_delete(new_owners),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def dismiss_warning(self, warning: DismissableWarning) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/dismiss-warning/invoke",
            body={"warning": warning},
        )

    def _set_etag_header(
        self, username: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(username).headers["ETag"]}
        return set_if_match_header(etag)


class HostConfigClient(RestApiClient):
    domain: DomainType = "host_config"

    def get(
        self, host_name: str, effective_attributes: bool = False, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/host_config/{host_name}",
            query_params={"effective_attributes": "true" if effective_attributes else "false"},
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        effective_attributes: bool | None = None,
        search: Mapping[str, object] | None = None,
        include_links: bool | None = None,
        fields: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=_only_set_keys(
                {
                    "effective_attributes": effective_attributes,
                    "include_links": include_links,
                    "fields": fields,
                    **(search or {}),
                }
            ),
            expect_ok=expect_ok,
        )

    def create(
        self,
        host_name: str,
        folder: str = "/",
        attributes: Mapping[str, Any] | Any | None = None,
        bake_agent: bool | None = None,
        expect_ok: bool = True,
        api_version: APIVersion | None = None,
    ) -> Response:
        if bake_agent is not None:  # noqa: SIM108
            query_params = {"bake_agent": "1" if bake_agent else "0"}
        else:
            query_params = {}
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=query_params,
            body={
                "host_name": host_name,
                "folder": folder,
                "attributes": attributes or {},
            },
            expect_ok=expect_ok,
            api_version=api_version,
        )

    def bulk_create(
        self,
        entries: list[dict[str, Any]],
        bake_agent: Literal["0", "1"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        url = f"/domain-types/{self.domain}/actions/bulk-create/invoke"
        if bake_agent is not None:
            url += "?bake_agent=" + bake_agent

        return self.request(
            "post",
            url=url,
            body={"entries": entries},
            expect_ok=expect_ok,
        )

    def create_cluster(
        self,
        host_name: str,
        folder: str = "/",
        nodes: list[str] | None = None,
        attributes: Mapping[str, Any] | None = None,
        bake_agent: bool | None = None,
        expect_ok: bool = True,
    ) -> Response:
        if bake_agent is not None:  # noqa: SIM108
            query_params = {"bake_agent": "1" if bake_agent else "0"}
        else:
            query_params = {}
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/clusters",
            query_params=query_params,
            body={
                "host_name": host_name,
                "folder": folder,
                "nodes": nodes or [],
                "attributes": attributes or {},
            },
            expect_ok=expect_ok,
        )

    def edit(
        self,
        host_name: str,
        attributes: Mapping[str, Any] | None = None,
        update_attributes: Mapping[str, Any] | None = None,
        remove_attributes: Sequence[str] | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body: dict[str, Any] = {}

        if attributes is not None:
            body["attributes"] = attributes

        if remove_attributes is not None:
            body["remove_attributes"] = remove_attributes

        if update_attributes is not None:
            body["update_attributes"] = update_attributes

        return self.request(
            "put",
            url=f"/objects/{self.domain}/" + host_name,
            body=body,
            expect_ok=expect_ok,
            headers=self._set_etag_header(host_name, etag),
        )

    def bulk_edit(
        self,
        entries: list[dict[str, Any]],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/bulk-update/invoke",
            body={"entries": entries},
            expect_ok=expect_ok,
        )

    def bulk_delete(
        self,
        entries: list[str],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/bulk-delete/invoke",
            body={"entries": entries},
            expect_ok=expect_ok,
        )

    def edit_property(
        self,
        host_name: str,
        property_name: str,
        property_value: Any,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{host_name}/properties/{property_name}",
            body=property_value,
            headers=self._set_etag_header(host_name, etag),
            expect_ok=expect_ok,
        )

    def delete(self, host_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{host_name}",
            expect_ok=expect_ok,
        )

    def move(
        self,
        host_name: str,
        target_folder: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/actions/move/invoke",
            body={"target_folder": target_folder},
            expect_ok=expect_ok,
            headers=self._set_etag_header(host_name, etag),
        )

    def rename(
        self,
        host_name: str,
        new_name: str,
        expect_ok: bool = True,
        follow_redirects: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{host_name}/actions/rename/invoke",
            body={"new_name": new_name},
            expect_ok=expect_ok,
            follow_redirects=follow_redirects,
            headers=self._set_etag_header(host_name, etag),
        )

    def rename_wait_for_completion(
        self, expect_ok: bool = True, follow_redirects: bool = True
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/wait-for-completion/invoke",
            expect_ok=expect_ok,
            follow_redirects=follow_redirects,
        )

    def register(
        self,
        host_name: str,
        uuid: str,
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/host_config_internal/{host_name}/actions/register/invoke",
            body={"uuid": uuid},
            headers=headers,
            expect_ok=expect_ok,
        )

    def register_via_token(
        self, host_name: str, token: str, uuid: str, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/host_config_internal/{host_name}/actions/register_via_token/invoke",
            body={"uuid": uuid},
            headers={"Authorization": f"CMK-TOKEN {token}"},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def _set_etag_header(
        self, host_name: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(host_name=host_name).headers["ETag"]}
        return set_if_match_header(etag)


DELETE_MODE = Literal["recursive", "abort_on_nonempty"]


class FolderClient(RestApiClient):
    domain: DomainType = "folder_config"

    def get(self, folder_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{folder_name}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        parent: str | None = None,
        recursive: bool = False,
        show_hosts: bool = False,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=_only_set_keys(
                {
                    "parent": parent,
                    "recursive": recursive,
                    "show_hosts": show_hosts,
                }
            ),
            expect_ok=expect_ok,
        )

    def get_hosts(
        self,
        folder_name: str,
        *,
        effective_attributes: bool | None = None,
        include_links: bool | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{folder_name}/collections/hosts",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "effective_attributes": effective_attributes,
                    "include_links": include_links,
                }
            ),
        )

    def create(
        self,
        title: str,
        parent: str,
        folder_name: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = {
            "title": title,
            "parent": parent,
            "attributes": attributes or {},
        }
        if folder_name is not None:
            body["name"] = folder_name

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def bulk_edit(
        self,
        entries: list[dict[str, Any]],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/bulk-update/invoke",
            body={"entries": entries},
            expect_ok=expect_ok,
        )

    def edit(
        self,
        folder_name: str,
        title: str | None = None,
        attributes: Mapping[str, Any] | None = None,
        update_attributes: Mapping[str, Any] | None = None,
        remove_attributes: list[str] | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body: dict[str, Any] = {"title": title} if title is not None else {}

        if attributes is not None:
            body["attributes"] = attributes

        if remove_attributes is not None:
            body["remove_attributes"] = remove_attributes

        if update_attributes is not None:
            body["update_attributes"] = update_attributes

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{folder_name}",
            headers=self._set_etag_header(folder_name, etag),
            body=body,
            expect_ok=expect_ok,
        )

    def move(
        self,
        folder_name: str,
        destination: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
        api_version: APIVersion | None = None,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{folder_name}/actions/move/invoke",
            body={"destination": destination},
            expect_ok=expect_ok,
            headers=self._set_etag_header(folder_name, etag),
            api_version=api_version,
        )

    def delete(
        self,
        folder_name: str,
        mode: DELETE_MODE | None = None,
        expect_ok: bool = True,
    ) -> Response:
        force_flag = f"?delete_mode={mode}" if mode is not None else ""

        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{folder_name}{force_flag}",
            expect_ok=expect_ok,
        )

    def _set_etag_header(
        self, folder_name: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(folder_name=folder_name).headers["ETag"]}
        return set_if_match_header(etag)


class AuxTagClient(RestApiClient):
    domain: DomainType = "aux_tag"

    def get(self, aux_tag_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{aux_tag_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(self, tag_data: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=tag_data,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        aux_tag_id: str,
        tag_data: dict[str, Any],
        expect_ok: bool = True,
        with_etag: bool = True,
    ) -> Response:
        headers = None
        if with_etag:
            headers = {
                "If-Match": self.get(aux_tag_id).headers["ETag"],
                "Accept": "application/json",
            }
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{aux_tag_id}",
            body=tag_data,
            headers=headers,
            expect_ok=expect_ok,
        )

    def delete(self, aux_tag_id: str, expect_ok: bool = True) -> Response:
        etag = self.get(aux_tag_id).headers["ETag"]
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{aux_tag_id}/actions/delete/invoke",
            headers={"If-Match": etag, "Accept": "application/json"},
            expect_ok=expect_ok,
        )


class MasterControlClient(RestApiClient):
    domain: DomainType = "master_control"

    def get(self, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{site_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        site_id: str,
        settings: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "patch",
            url=f"/objects/{self.domain}/{site_id}",
            body=settings,
            expect_ok=expect_ok,
        )


class GraphTimerangeClient(RestApiClient):
    domain: DomainType = "graph_timerange"
    default_version = APIVersion.UNSTABLE

    def get(self, graph_timerange_index: int, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{graph_timerange_index}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class GraphClient(RestApiClient):
    domain: DomainType = "graph"
    default_version = APIVersion.INTERNAL

    def fetch_data(
        self,
        internal: Mapping[str, object],
        requested_time_range: Mapping[str, int],
        consolidation_function: Literal["min", "max", "avg"],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/fetch_data/invoke",
            body={
                # `internal` is an Annotated[..., Json] field, i.e. a JSON-encoded string on the wire
                "internal": json.dumps(internal),
                "requested_time_range": requested_time_range,
                "consolidation_function": consolidation_function,
            },
            expect_ok=expect_ok,
        )

    def resolve_color(
        self,
        metric_name: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/resolve_color/invoke",
            body={"metric_name": metric_name},
            expect_ok=expect_ok,
        )

    def discover_template_graphs(
        self,
        hostname: str,
        service_description: str,
        site: str | None = None,
        graph_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_template_graphs/invoke",
            body={
                "hostname": hostname,
                "service_description": service_description,
                "site": site,
                "graph_id": graph_id,
            },
            expect_ok=expect_ok,
        )

    def discover_single_timeseries_graphs(
        self,
        hostname: str,
        service_description: str,
        metric: str,
        color: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_single_timeseries_graphs/invoke",
            body={
                "hostname": hostname,
                "service_description": service_description,
                "metric": metric,
                "color": color,
            },
            expect_ok=expect_ok,
        )

    def translate_metric_names(
        self,
        hostname: str,
        service_description: str,
        site: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/translate_metric_names/invoke",
            body={
                "hostname": hostname,
                "service_description": service_description,
                "site": site,
            },
            expect_ok=expect_ok,
        )

    def fetch_context_menu(self, add_type: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/fetch_context_menu/invoke",
            query_params={"add_type": add_type},
            expect_ok=expect_ok,
        )

    def export(
        self,
        specification: Mapping[str, Any],
        target: str,
        consolidation_function: str = "max",
        time_start: int | None = None,
        time_end: int | None = None,
        y_range_min: float | None = None,
        y_range_max: float | None = None,
        time_zone: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        # y_range_min/y_range_max are omittable, not nullable: the schema has no `None` variant, so
        # an absent bound must be a missing key, never an explicit `null`.
        body: dict[str, Any] = {
            "specification": specification,
            "target": target,
            "consolidation_function": consolidation_function,
            "time_start": time_start,
            "time_end": time_end,
        }
        if y_range_min is not None:
            body["y_range_min"] = y_range_min
        if y_range_max is not None:
            body["y_range_max"] = y_range_max
        if time_zone is not None:
            body["time_zone"] = time_zone
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/export/invoke",
            body=body,
            expect_ok=expect_ok,
        )

    def add_to_visual(
        self,
        specification: Mapping[str, Any],
        family: str,
        target_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/add_to_visual/invoke",
            body={"specification": specification, "family": family, "id": target_id},
            expect_ok=expect_ok,
        )

    def add_to_container(
        self,
        specification: Mapping[str, Any],
        internal: Mapping[str, object],
        family: str,
        target_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/add_to_container/invoke",
            body={
                "specification": specification,
                # an Annotated[..., Json] field, i.e. a JSON-encoded string on the wire
                "internal": json.dumps(internal),
                "family": family,
                "id": target_id,
            },
            expect_ok=expect_ok,
        )

    def discover_combined_graphs(
        self,
        context: Mapping[str, Mapping[str, str]],
        graph_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_combined_graphs/invoke",
            body={
                "context": context,
                "graph_id": graph_id,
            },
            expect_ok=expect_ok,
        )

    def discover_average_scatterplot_graphs(
        self,
        context: Mapping[str, Mapping[str, str]],
        metric: str,
        metric_color: str | None = None,
        average_color: str | None = None,
        median_color: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_average_scatterplot_graphs/invoke",
            body={
                "context": context,
                "metric": metric,
                "metric_color": metric_color,
                "average_color": average_color,
                "median_color": median_color,
            },
            expect_ok=expect_ok,
        )

    def discover_saved_custom_graph(
        self,
        name: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_custom_graphs/invoke",
            body={
                "type": "saved",
                "name": name,
            },
            expect_ok=expect_ok,
        )

    def discover_inline_custom_graph(
        self,
        definition: Mapping[str, object],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_custom_graphs/invoke",
            body={
                "type": "inline",
                "definition": definition,
            },
            expect_ok=expect_ok,
        )

    def discover_problem_percentage_graphs(
        self,
        context: Mapping[str, Mapping[str, str]],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/discover_problem_percentage_graphs/invoke",
            body={
                "context": context,
            },
            expect_ok=expect_ok,
        )

    def get_pin(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/get_pin/invoke",
            expect_ok=expect_ok,
        )

    def set_pin(self, pin_time: int | None, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/set_pin/invoke",
            body={"pin_time": pin_time},
            expect_ok=expect_ok,
        )


class CustomGraphClient(RestApiClient):
    domain: DomainType = "custom_graph"
    default_version = APIVersion.UNSTABLE

    def create(
        self,
        name: str,
        title: str,
        data_sources: Sequence[Mapping[str, object]],
        graph_options: Mapping[str, object],
        *,
        description: str = "",
        topic: str = "my_workplace",
        sort_index: int = 99,
        hidden: bool = False,
        is_show_more: bool = False,
        public: Mapping[str, object] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body={
                "name": name,
                "title": title,
                "metadata": {
                    "description": description,
                    "topic": topic,
                    "sort_index": sort_index,
                    "hidden": hidden,
                    "is_show_more": is_show_more,
                    "public": public if public is not None else {"type": "private"},
                },
                "content": {
                    "graph_options": graph_options,
                    "data_sources": data_sources,
                },
            },
            expect_ok=expect_ok,
        )

    def get(self, name: str, owner: str | None = None, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{name}",
            query_params=_only_set_keys({"owner": owner}),
            expect_ok=expect_ok,
        )

    def edit(
        self,
        name: str,
        title: str,
        data_sources: Sequence[Mapping[str, object]],
        graph_options: Mapping[str, object],
        *,
        description: str = "",
        topic: str = "my_workplace",
        sort_index: int = 99,
        hidden: bool = False,
        is_show_more: bool = False,
        public: Mapping[str, object] | None = None,
        owner: str | None = None,
        etag: IF_MATCH_HEADER_OPTIONS = "valid_etag",
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{name}",
            query_params=_only_set_keys({"owner": owner}),
            body={
                "title": title,
                "metadata": {
                    "description": description,
                    "topic": topic,
                    "sort_index": sort_index,
                    "hidden": hidden,
                    "is_show_more": is_show_more,
                    "public": public if public is not None else {"type": "private"},
                },
                "content": {
                    "graph_options": graph_options,
                    "data_sources": data_sources,
                },
            },
            headers=self._set_etag_header(name, owner, etag),
            expect_ok=expect_ok,
        )

    def delete(
        self,
        name: str,
        owner: str | None = None,
        etag: IF_MATCH_HEADER_OPTIONS = "valid_etag",
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{name}",
            query_params=_only_set_keys({"owner": owner}),
            headers={
                **(self._set_etag_header(name, owner, etag) or {}),
                "Accept": "application/json",
            },
            expect_ok=expect_ok,
        )

    def list_metadata(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url="/domain-types/custom_graph_metadata/collections/all",
            expect_ok=expect_ok,
        )

    def fetch_data(
        self,
        data_sources: Sequence[Mapping[str, object]],
        graph_options: Mapping[str, object],
        requested_time_range: Mapping[str, int],
        consolidation_function: Literal["min", "max", "avg"],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/fetch_data/invoke",
            body={
                "content": {
                    "graph_options": graph_options,
                    "data_sources": data_sources,
                },
                "requested_time_range": requested_time_range,
                "consolidation_function": consolidation_function,
            },
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def designer_config(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/designer_config/invoke",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def _set_etag_header(
        self, name: str, owner: str | None, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(name, owner).headers["ETag"]}
        return set_if_match_header(etag)


class SidebarElementClient(RestApiClient):
    domain: DomainType = "sidebar_element"
    default_version = APIVersion.UNSTABLE

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class TimePeriodClient(RestApiClient):
    domain: DomainType = "time_period"

    def get(self, time_period_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{time_period_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def delete(self, time_period_id: str, expect_ok: bool = True) -> Response:
        etag = self.get(time_period_id).headers["ETag"]
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{time_period_id}",
            headers={"If-Match": etag, "Accept": "application/json"},
            expect_ok=expect_ok,
        )

    def create(self, time_period_data: dict[str, object], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=time_period_data,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        time_period_id: str,
        time_period_data: dict[str, object],
        expect_ok: bool = True,
    ) -> Response:
        etag = self.get(time_period_id).headers["ETag"]
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{time_period_id}",
            body=time_period_data,
            expect_ok=expect_ok,
            headers={"If-Match": etag, "Accept": "application/json"},
        )


class RuleClient(RestApiClient):
    domain: DomainType = "rule"

    def get(self, rule_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{rule_id}",
            expect_ok=expect_ok,
        )

    def list(self, ruleset: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "ruleset_name": ruleset,
                }
            ),
        )

    def delete(self, rule_id: str, expect_ok: bool = True) -> Response:
        etag = self.get(rule_id).headers["ETag"]
        resp = self.request(
            "delete",
            url=f"/objects/{self.domain}/{rule_id}",
            headers={"If-Match": etag, "Accept": "application/json"},
            expect_ok=expect_ok,
        )
        if expect_ok:
            resp.assert_status_code(HTTPStatus.NO_CONTENT)
        return resp

    def create(
        self,
        ruleset: str,
        conditions: RuleConditions | None = None,
        folder: str = "~",
        value_raw: str | None = None,
        properties: RuleProperties | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = _only_set_keys(
            {
                "ruleset": ruleset,
                "folder": folder,
                "properties": properties,
                "value_raw": value_raw,
                "conditions": conditions,
            }
        )

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def move(self, rule_id: str, options: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{rule_id}/actions/move/invoke",
            body=options,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        rule_id: str,
        value_raw: str | None = None,
        conditions: RuleConditions | None = None,
        properties: RuleProperties | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = _only_set_keys(
            {
                "properties": properties if properties is not None else {},
                "value_raw": value_raw,
                "conditions": conditions,
            }
        )

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{rule_id}",
            body=body,
            expect_ok=expect_ok,
        )


class RulesetClient(RestApiClient):
    domain: DomainType = "ruleset"

    def get(self, ruleset_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{ruleset_id}",
            expect_ok=expect_ok,
        )

    def list(
        self,
        *,
        fulltext: str | None = None,
        folder: str | None = None,
        deprecated: bool | None = None,
        used: bool | None = None,
        group: str | None = None,
        name: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "fulltext": fulltext,
                    "folder": folder,
                    "deprecated": deprecated,
                    "used": used,
                    "group": group,
                    "name": name,
                }
            ),
        )


class HostTagGroupClient(RestApiClient):
    domain: DomainType = "host_tag_group"

    def create(
        self,
        ident: str,
        title: str,
        tags: list[dict[str, str | list[str]]],
        topic: str | None = None,
        help_text: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = {"id": ident, "title": title, "tags": tags}
        if help_text is not None:
            body["help"] = help_text
        if topic is not None:
            body["topic"] = topic

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, ident: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{ident}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def delete(
        self,
        ident: str,
        repair: bool | None = None,
        mode: Literal["abort", "delete", "remove"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        params: dict[str, Any] = {}
        if repair is not None:
            params["repair"] = repair
        if mode is not None:
            params["mode"] = mode
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{ident}",
            query_params=params,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        ident: str,
        title: str | None = None,
        help_text: str | None = None,
        tags: list[dict[str, str]] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        etag = self.get(ident).headers["ETag"]
        body: dict[str, Any] = {"id": ident}
        if title is not None:
            body["title"] = title
        if help_text is not None:
            body["help"] = help_text
        if tags is not None:
            body["tags"] = tags
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{ident}",
            body=body,
            expect_ok=expect_ok,
            headers={"If-Match": etag, "Accept": "application/json"},
        )


class CustomHostAttrClient(RestApiClient):
    domain: DomainType = "custom_host_attribute"

    def create(
        self,
        name: str,
        title: str,
        topic: str | None = None,
        help_text: str | None = None,
        show_in_table: bool | None = None,
        add_custom_macro: bool | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"name": name, "title": title}
        if topic is not None:
            body["topic"] = topic
        if help_text is not None:
            body["help"] = help_text
        if show_in_table is not None:
            body["show_in_table"] = show_in_table
        if add_custom_macro is not None:
            body["add_custom_macro"] = add_custom_macro
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{name}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        name: str,
        title: str | None = None,
        topic: str | None = None,
        help_text: str | None = None,
        show_in_table: bool | None = None,
        add_custom_macro: bool | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if topic is not None:
            body["topic"] = topic
        if help_text is not None:
            body["help"] = help_text
        if show_in_table is not None:
            body["show_in_table"] = show_in_table
        if add_custom_macro is not None:
            body["add_custom_macro"] = add_custom_macro
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{name}",
            body=body,
            expect_ok=expect_ok,
            headers=self._set_etag_header(name, etag),
        )

    def delete(
        self,
        name: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{name}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(name, etag),
        )

    def _set_etag_header(
        self, name: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(name).headers["ETag"]}
        return set_if_match_header(etag)


class PasswordClient(RestApiClient):
    domain: DomainType = "password"

    def create(
        self,
        ident: str,
        title: str,
        password: str,
        shared: Sequence[str],
        editable_by: str | None = None,
        comment: str | None = None,
        customer: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = _only_set_keys(
            {
                "ident": ident,
                "title": title,
                "password": password,
                "shared": shared,
                "editable_by": editable_by,
                "comment": comment,
            }
        )
        if version.edition(paths.omd_root) is version.Edition.ULTIMATEMT:
            body["customer"] = customer if customer is not None else "provider"
        elif customer is not None:
            body["customer"] = customer

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, ident: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{ident}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        ident: str,
        title: str | None = None,
        comment: str | None = None,
        editable_by: str | None = None,
        password: str | None = None,
        shared: Sequence[str] | None = None,
        customer: str | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body = _only_set_keys(
            {
                "title": title,
                "comment": comment,
                "editable_by": editable_by,
                "password": password,
                "shared": shared,
            }
        )
        if customer is not None:
            body["customer"] = customer

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{ident}",
            body=body,
            expect_ok=expect_ok,
            headers=self._set_etag_header(ident, etag),
        )

    def delete(
        self,
        ident: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{ident}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(ident, etag),
        )

    def _set_etag_header(
        self, ident: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(ident).headers["ETag"]}
        return set_if_match_header(etag)


class MapsClient(RestApiClient):
    domain: DomainType = "map"
    default_version = APIVersion.UNSTABLE

    def create(
        self,
        config: dict[str, Any],
        visibility: dict[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"config": config}
        if visibility is not None:
            body["visibility"] = visibility
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{name}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        name: str,
        config: dict[str, Any],
        visibility: dict[str, Any] | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body: dict[str, Any] = {"config": config}
        if visibility is not None:
            body["visibility"] = visibility
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{name}",
            body=body,
            expect_ok=expect_ok,
            headers=self._set_etag_header(name, etag),
        )

    def delete(
        self,
        name: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{name}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(name, etag),
        )

    def get_authoring_settings(self, expect_ok: bool = True) -> Response:
        # Internal: the SPA's own editor defaults, not part of the public API.
        return self.request(
            "get",
            url="/domain-types/maps_settings/collections/all",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    # The endpoints below are internal too: they back the Maps SPA only.

    def _internal_get(
        self, url: str, query_params: Mapping[str, str] | None, expect_ok: bool
    ) -> Response:
        return self.request(
            "get",
            url=url,
            query_params=query_params,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def _internal_post(self, url: str, body: dict[str, Any], expect_ok: bool) -> Response:
        return self.request(
            "post", url=url, body=body, expect_ok=expect_ok, api_version=APIVersion.INTERNAL
        )

    def get_host_geo(self, host_name: str, expect_ok: bool = True) -> Response:
        return self._internal_get(f"/objects/maps_host_geo/{host_name}", None, expect_ok)

    def get_perf_metrics(
        self, host_name: str, service_description: str | None = None, expect_ok: bool = True
    ) -> Response:
        query = {"host_name": host_name}
        if service_description is not None:
            query["service_description"] = service_description
        return self._internal_get(
            "/domain-types/maps_perf_metrics/collections/all", query, expect_ok
        )

    def get_group_members(
        self, group_type: str, group_name: str, expect_ok: bool = True
    ) -> Response:
        return self._internal_get(
            "/domain-types/maps_member/collections/group",
            {"group_type": group_type, "group_name": group_name},
            expect_ok,
        )

    def get_dyngroup_members(
        self, object_filter: str, object_types: str = "host", expect_ok: bool = True
    ) -> Response:
        return self._internal_get(
            "/domain-types/maps_member/collections/dyngroup",
            {"object_filter": object_filter, "object_types": object_types},
            expect_ok,
        )

    def show_host_members(self, host_names: list[str], expect_ok: bool = True) -> Response:
        return self._internal_post(
            "/domain-types/maps_member/actions/show-hosts/invoke",
            {"host_names": host_names},
            expect_ok,
        )

    def search_members(
        self, terms: list[dict[str, str]], host_names: list[str], expect_ok: bool = True
    ) -> Response:
        return self._internal_post(
            "/domain-types/maps_member/actions/search/invoke",
            {"terms": terms, "host_names": host_names},
            expect_ok,
        )

    def get_folders(self, expect_ok: bool = True) -> Response:
        return self._internal_get("/domain-types/maps_folder/collections/all", None, expect_ok)

    def get_sites(self, expect_ok: bool = True) -> Response:
        return self._internal_get("/domain-types/maps_site/collections/all", None, expect_ok)

    def resolve_metric_info(self, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self._internal_post(
            "/domain-types/maps_metric_info/actions/resolve/invoke", body, expect_ok
        )

    def bulk_resolve_metric_info(
        self, entries: list[dict[str, str]], expect_ok: bool = True
    ) -> Response:
        return self._internal_post(
            "/domain-types/maps_metric_info/actions/bulk-resolve/invoke",
            {"entries": entries},
            expect_ok,
        )

    def get_aggregations(self, expect_ok: bool = True) -> Response:
        return self._internal_get("/domain-types/maps_aggregation/collections/all", None, expect_ok)

    def get_aggregation_tree(self, aggregation_id: str, expect_ok: bool = True) -> Response:
        return self._internal_post(
            "/domain-types/maps_aggregation/actions/show-tree/invoke",
            {"aggregation_id": aggregation_id},
            expect_ok,
        )

    def get_aggregation_states(
        self, aggregation_ids: list[str], expect_ok: bool = True
    ) -> Response:
        return self._internal_post(
            "/domain-types/maps_aggregation/actions/show-states/invoke",
            {"aggregation_ids": aggregation_ids},
            expect_ok,
        )

    def get_images(self, expect_ok: bool = True) -> Response:
        return self._internal_get("/domain-types/maps_image/collections/all", None, expect_ok)

    def get_image_usage(self, name: str, expect_ok: bool = True) -> Response:
        return self._internal_get(
            f"/objects/maps_image/{name}/actions/usage/invoke", None, expect_ok
        )

    def get_session(self, expect_ok: bool = True) -> Response:
        return self._internal_get("/domain-types/maps_session/collections/all", None, expect_ok)

    def get_signed_map(self, name: str, expect_ok: bool = True) -> Response:
        return self._internal_get(f"/objects/maps_signed_map/{name}", None, expect_ok)

    def resolve_access(
        self,
        body: dict[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/maps_access/actions/resolve/invoke",
            body=body,
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def resolve_link_targets(
        self,
        body: dict[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/maps_link_targets/actions/resolve/invoke",
            body=body,
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def show_monitored_sites(
        self,
        body: dict[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/maps_monitored_sites/actions/show/invoke",
            body=body,
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def run_command(self, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url="/domain-types/maps_command/actions/run/invoke",
            body=body,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def get_form_schema(
        self, spec: str, data: dict[str, Any] | None = None, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/maps_form/{spec}/actions/schema/invoke",
            body={} if data is None else {"data": data},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def parse_form(self, spec: str, data: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/maps_form/{spec}/actions/parse/invoke",
            body={"data": data},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def upload_image(
        self, filename: str, content_type: str, content: bytes, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/maps_image/collections/all",
            body={
                "filename": filename,
                "content_type": content_type,
                "content": base64.b64encode(content).decode("ascii"),
            },
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_image(self, name: str, force: bool = False, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/maps_image/{name}",
            query_params={"force": "true" if force else "false"},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def upload_background(
        self,
        name: str,
        filename: str,
        content_type: str,
        content: bytes,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/map/{name}/actions/upload-background/invoke",
            body={
                "filename": filename,
                "content_type": content_type,
                "content": base64.b64encode(content).decode("ascii"),
            },
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_background(self, name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/map/{name}/actions/delete-background/invoke",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def parse_cfg(self, filename: str, content: bytes, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url="/domain-types/map/actions/parse-cfg/invoke",
            body={"filename": filename, "content": base64.b64encode(content).decode("ascii")},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def _set_etag_header(
        self, name: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(name).headers["ETag"]}
        return set_if_match_header(etag)


class CustomerClient(RestApiClient):
    domain: DomainType = "customer"

    def create(
        self,
        customer_id: str,
        name: str,
        macros: Sequence[Mapping[str, str]] | None = None,
        customer_report_layout: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"id": customer_id, "name": name}
        if macros is not None:
            body["macros"] = list(macros)
        if customer_report_layout is not None:
            body["customer_report_layout"] = customer_report_layout
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, customer_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{customer_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        customer_id: str,
        name: str | None = None,
        macros: Sequence[Mapping[str, str]] | None = None,
        customer_report_layout: str | None = None,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if macros is not None:
            body["macros"] = list(macros)
        if customer_report_layout is not None:
            body["customer_report_layout"] = customer_report_layout
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{customer_id}",
            body=body,
            expect_ok=expect_ok,
            headers=self._set_etag_header(customer_id, etag),
        )

    def delete(
        self,
        customer_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{customer_id}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(customer_id, etag),
        )

    def _set_etag_header(
        self, customer_id: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(customer_id).headers["ETag"]}
        return set_if_match_header(etag)


class AgentClient(RestApiClient):
    domain: DomainType = "agent"

    def bake(self, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/bake/invoke",
            expect_ok=expect_ok,
        )

    def bake_status(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/baking_status/invoke",
            expect_ok=expect_ok,
        )

    def bake_and_sign(self, key_id: str, passphrase: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/bake_and_sign/invoke",
            body={"key_id": key_id, "passphrase": passphrase},
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create_download_token(
        self, body: Mapping[str, Any] | None = None, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/agent_download_token/collections/all",
            body=dict(body) if body else {},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_registration_token(
        self,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/agent_registration_token/collections/all",
            body=dict(body),
            headers=headers,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def download_by_host_via_token(
        self,
        token: str,
        *,
        os_type: str = "linux_tgz",
        agent_type: str = "host_name",
        host_name: str | None = None,
        folder: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        query_params: dict[str, str] = {"os_type": os_type, "agent_type": agent_type}
        if host_name is not None:
            query_params["host_name"] = host_name
        if folder is not None:
            query_params["folder"] = folder
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/download_by_host_via_token/invoke",
            query_params=query_params,
            headers={
                "Authorization": f"CMK-TOKEN {token}",
                "Accept": "application/octet-stream",
            },
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )


class AgentDeploymentInternalClient(RestApiClient):
    domain: DomainType = "agent_deployment_internal"
    default_version = APIVersion.INTERNAL

    def status(
        self,
        host_name: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/actions/status/invoke",
            body=dict(body),
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
        )

    def download(
        self,
        host_name: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/actions/download/invoke",
            body=dict(body),
            headers={"Accept": "application/octet-stream", **(headers or {})},
            expect_ok=expect_ok,
        )


class AgentDeploymentForwardedClient(RestApiClient):
    domain: DomainType = "agent_deployment_forwarded"
    default_version = APIVersion.INTERNAL

    def status(
        self,
        host_name: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/actions/status/invoke",
            body=dict(body),
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
        )

    def download(
        self,
        host_name: str,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/actions/download/invoke",
            body=dict(body),
            headers={"Accept": "application/octet-stream", **(headers or {})},
            expect_ok=expect_ok,
        )


class AgentUpdaterUsageClient(RestApiClient):
    domain: DomainType = "agent"
    default_version = APIVersion.INTERNAL

    def get(
        self,
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/updater_usage/invoke",
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
        )


class DowntimeClient(RestApiClient):
    domain: DomainType = "downtime"
    type FindByType = Literal["query", "by_id", "params", "hostgroup", "servicegroup"]

    def get(self, downtime_id: int, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{downtime_id}?site_id={site_id}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        host_name: str | None = None,
        service_description: str | None = None,
        query: str | None = None,
        downtime_type: Literal["host", "service", "both"] = "both",
        site_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "downtime_type": downtime_type,
                    "host_name": host_name,
                    "service_description": service_description,
                    "query": query,
                    "site_id": site_id,
                }
            ),
        )

    def create_for_host(
        self,
        start_time: datetime.datetime | str,
        end_time: datetime.datetime | str,
        recur: str | None = None,
        duration: int | None = None,
        comment: str | None = None,
        host_name: str | None = None,
        hostgroup_name: str | None = None,
        query: str | None = None,
        downtime_type: Literal["host", "hostgroup", "host_by_query"] = "host",
        expect_ok: bool = True,
    ) -> Response:
        body = {
            "downtime_type": downtime_type,
            "start_time": (start_time if isinstance(start_time, str) else start_time.isoformat()),
            "end_time": end_time if isinstance(end_time, str) else end_time.isoformat(),
            "recur": recur,
            "comment": comment,
            "duration": duration,
        }

        if downtime_type == "host":
            body.update({"host_name": host_name})

        elif downtime_type == "hostgroup":
            body.update({"hostgroup_name": hostgroup_name})

        else:
            body.update({"query": query})

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/host",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def create_for_services(
        self,
        start_time: datetime.datetime | str,
        end_time: datetime.datetime | str,
        recur: str | None = None,
        duration: int | None = None,
        comment: str | None = None,
        host_name: str | None = None,
        servicegroup_name: str | None = None,
        query: str | None = None,
        service_descriptions: list[str] | None = None,
        downtime_type: Literal["service", "servicegroup", "service_by_query"] = "service",
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "downtime_type": downtime_type,
            "start_time": (start_time if isinstance(start_time, str) else start_time.isoformat()),
            "end_time": end_time if isinstance(end_time, str) else end_time.isoformat(),
            "recur": recur,
            "duration": duration,
            "comment": comment,
            "host_name": host_name,
        }

        if downtime_type == "service":
            body.update({"host_name": host_name, "service_descriptions": service_descriptions})

        elif downtime_type == "servicegroup":
            body.update({"servicegroup_name": servicegroup_name})

        else:
            body.update({"query": query})

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/service",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def delete(
        self,
        delete_type: FindByType,
        site_id: str | None = None,
        downtime_id: str | None = None,
        query: str | None = None,
        host_name: str | None = None,
        host_group: str | None = None,
        service_group: str | None = None,
        service_descriptions: list[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "delete_type": delete_type,
        }
        self._update_find_by_type(
            body,
            delete_type,
            site_id,
            downtime_id,
            query,
            host_name,
            host_group,
            service_group,
            service_descriptions,
        )

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def modify(
        self,
        modify_type: FindByType,
        site_id: str | None = None,
        downtime_id: str | None = None,
        query: str | None = None,
        host_name: str | None = None,
        host_group: str | None = None,
        service_group: str | None = None,
        service_descriptions: list[str] | None = None,
        comment: str | None = None,
        end_time: str | int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "modify_type": modify_type,
            "comment": comment,
        }
        self._update_find_by_type(
            body,
            modify_type,
            site_id,
            downtime_id,
            query,
            host_name,
            host_group,
            service_group,
            service_descriptions,
        )

        if end_time is not None:
            body["end_time"] = {
                "value": end_time,
                "modify_type": "relative" if isinstance(end_time, int) else "absolute",
            }

        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/modify/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    @staticmethod
    def _update_find_by_type(
        body: dict[str, object],
        find_type: FindByType,
        site_id: str | None = None,
        downtime_id: str | None = None,
        query: str | None = None,
        host_name: str | None = None,
        host_group: str | None = None,
        service_group: str | None = None,
        service_descriptions: list[str] | None = None,
    ) -> None:
        if find_type == "by_id":
            body.update({"downtime_id": downtime_id, "site_id": site_id})

        elif find_type == "query":
            body.update({"query": query})

        elif find_type == "hostgroup":
            body.update({"hostgroup_name": host_group})

        elif find_type == "servicegroup":
            body.update({"servicegroup_name": service_group})

        else:
            body.update({"host_name": host_name, "service_descriptions": service_descriptions})


class GroupConfig(RestApiClient):
    domain: DomainType

    def get(self, group_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{group_id}",
            expect_ok=expect_ok,
        )

    def bulk_create(self, groups: tuple[dict[str, str], ...], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            f"/domain-types/{self.domain}/actions/bulk-create/invoke",
            body={"entries": groups},
            expect_ok=expect_ok,
        )

    def list(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def bulk_edit(self, groups: tuple[dict[str, str], ...], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            f"/domain-types/{self.domain}/actions/bulk-update/invoke",
            body={"entries": groups},
            expect_ok=expect_ok,
        )

    def create(
        self,
        name: str,
        alias: str,
        customer: str | None = None,
        inventory_paths: APIInventoryPaths | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"name": name, "alias": alias}
        if inventory_paths:
            body["inventory_paths"] = inventory_paths
        if version.edition(paths.omd_root) is version.Edition.ULTIMATEMT:
            body["customer"] = customer if customer is not None else "provider"

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )


class HostGroupClient(GroupConfig):
    domain: DomainType = "host_group_config"


class ServiceGroupClient(GroupConfig):
    domain: DomainType = "service_group_config"


class ContactGroupClient(GroupConfig):
    domain: DomainType = "contact_group_config"


class SiteManagementClient(RestApiClient):
    domain: DomainType = "site_connection"

    def get(self, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{site_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def login(self, site_id: str, username: str, password: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{site_id}/actions/login/invoke",
            body={"username": username, "password": password},
            expect_ok=expect_ok,
        )

    def logout(self, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{site_id}/actions/logout/invoke",
            expect_ok=expect_ok,
        )

    def create(self, site_config: SiteConfig, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body={"site_config": site_config},
            expect_ok=expect_ok,
        )

    def update(self, site_id: str, site_config: SiteConfig, expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{site_id}",
            body={"site_config": site_config},
            expect_ok=expect_ok,
        )

    def delete(self, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{site_id}/actions/delete/invoke",
            expect_ok=expect_ok,
        )


class HostClient(RestApiClient):
    domain: Literal["host"] = "host"

    def get(self, host_name: str, columns: Sequence[str], expect_ok: bool = True) -> Response:
        url = f"/objects/host/{host_name}"
        if columns:
            url = f"{url}?{'&'.join(f'columns={c}' for c in columns)}"

        return self.request(
            "get",
            url=url,
            expect_ok=expect_ok,
        )

    def list_all(
        self,
        query: dict[str, Any],
        columns: Sequence[str] = ("name",),
        expect_ok: bool = True,
    ) -> Response:
        params = {"query": query, "columns": columns}
        return self.request(
            "post",
            url="/domain-types/host/collections/all",
            body=params,
            expect_ok=expect_ok,
        )

    def get_service(
        self,
        host_name: str,
        service_description: str,
        *,
        columns: Sequence[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/host/{host_name}/actions/show_service/invoke",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "service_description": service_description,
                    "columns": columns,
                }
            ),
        )

    def get_all_services(
        self,
        host_name: str,
        *,
        query: dict[str, object] | None = None,
        columns: Sequence[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{host_name}/collections/services",
            expect_ok=expect_ok,
            body=_only_set_keys(
                {
                    "query": query,
                    "columns": columns,
                }
            ),
        )


class RuleNotificationClient(RestApiClient):
    domain: DomainType = "notification_rule"

    def get(self, rule_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{rule_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(self, rule_config: APINotificationRule, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body={"rule_config": rule_config},
            expect_ok=expect_ok,
        )

    def edit(
        self, rule_id: str, rule_config: APINotificationRule, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{rule_id}",
            body={"rule_config": rule_config},
            expect_ok=expect_ok,
        )

    def delete(self, rule_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{rule_id}/actions/delete/invoke",
            expect_ok=expect_ok,
        )

    def move(
        self,
        rule_id: str,
        position: Literal[
            "top_of_list", "bottom_of_list", "before_specific_rule", "after_specific_rule"
        ],
        dest_rule_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"position": position}
        if dest_rule_id is not None:
            body["rule_id"] = dest_rule_id
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{rule_id}/actions/move/invoke",
            body=body,
            expect_ok=expect_ok,
        )


class EventConsoleClient(RestApiClient):
    domain: DomainType = "event_console"

    def get(
        self,
        event_id: str,
        site_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{event_id}?site_id={site_id}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        query: str | None = None,
        host: str | None = None,
        application: str | None = None,
        state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        phase: Literal["open", "ack"] | None = None,
        site_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "query": query,
                    "host": host,
                    "application": application,
                    "state": state,
                    "phase": phase,
                    "site_id": site_id,
                }
            ),
        )

    def update_and_acknowledge(
        self,
        event_id: str,
        site_id: str | None = None,
        change_comment: str | None = None,
        change_contact: str | None = None,
        expect_ok: bool = True,
        phase: Literal["open", "ack"] | None = None,
    ) -> Response:
        body = {
            "change_comment": change_comment,
            "change_contact": change_contact,
            "phase": phase,
        }

        if site_id is not None:
            body.update({"site_id": site_id})

        return self.request(
            "post",
            url=f"/objects/{self.domain}/{event_id}/actions/update_and_acknowledge/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def update_and_acknowledge_multiple(
        self,
        filter_type: Literal["query", "params", "all"],
        site_id: str | None = None,
        phase: Literal["open", "ack"] | None = None,
        change_comment: str | None = None,
        change_contact: str | None = None,
        query: str | None = None,
        host: str | None = None,
        application: str | None = None,
        state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "site_id": site_id,
            "filter_type": filter_type,
            "change_comment": change_comment,
            "change_contact": change_contact,
            "phase": phase,
        }

        if filter_type == "query":
            body.update({"query": query})
        elif filter_type == "params":
            filters = {"state": state, "host": host, "application": application}
            body.update({"filters": {k: v for k, v in filters.items() if v is not None}})

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/update_and_acknowledge/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def change_event_state(
        self,
        event_id: str,
        site_id: str | None = None,
        new_state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "new_state": new_state,
            "site_id": site_id,
        }

        return self.request(
            "post",
            url=f"/objects/{self.domain}/{event_id}/actions/change_state/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def change_multiple_event_states(
        self,
        filter_type: Literal["query", "params"],
        new_state: Literal["warning", "ok", "critical", "unknown"],
        site_id: str | None = None,
        query: str | None = None,
        host: str | None = None,
        application: str | None = None,
        state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        phase: Literal["open", "ack"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "site_id": site_id,
            "filter_type": filter_type,
            "new_state": new_state,
        }

        if filter_type == "query":
            body.update({"query": query})
        else:
            filters = {
                "state": state,
                "host": host,
                "application": application,
                "phase": phase,
            }
            body.update({"filters": {k: v for k, v in filters.items() if v is not None}})

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/change_state/invoke",
            body={k: v for k, v in body.items() if v is not None},
            expect_ok=expect_ok,
        )

    def delete(
        self,
        filter_type: Literal["by_id", "query", "params"],
        site_id: str | None = None,
        query: str | None = None,
        event_id: int | None = None,
        host: str | None = None,
        application: str | None = None,
        state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        phase: Literal["open", "ack"] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {"filter_type": filter_type}

        if site_id is not None:
            body.update({"site_id": site_id})

        if filter_type == "by_id":
            body.update({"event_id": event_id})

        elif filter_type == "query":
            body.update({"query": query})

        else:
            filters = {
                "state": state,
                "host": host,
                "application": application,
                "phase": phase,
            }
            body.update({"filters": {k: v for k, v in filters.items() if v is not None}})

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body=body,
            expect_ok=expect_ok,
        )


class CommentClient(RestApiClient):
    domain: DomainType = "comment"

    def delete(
        self,
        delete_type: str,
        site_id: str | None = None,
        comment_id: Any | None = None,
        host_name: str | None = None,
        service_descriptions: Sequence[str] | None = None,
        query: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body = _only_set_keys(
            {
                "site_id": site_id,
                "delete_type": delete_type,
                "comment_id": comment_id,
                "host_name": host_name,
                "service_descriptions": service_descriptions,
                "query": query,
            }
        )

        res = self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body=body,
            expect_ok=expect_ok,
        )

        if expect_ok:
            res.assert_status_code(HTTPStatus.NO_CONTENT)

        return res

    def create_for_host(
        self,
        comment: str,
        comment_type: str = "host",
        host_name: str | None = None,
        query: Mapping[str, Any] | str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = _only_set_keys(
            {
                "comment": comment,
                "comment_type": comment_type,
                "host_name": host_name,
                "query": query,
            }
        )

        return self._create(body, "host", expect_ok)

    def create_for_service(
        self,
        comment: str,
        comment_type: str = "service",
        host_name: str | None = None,
        query: Mapping[str, Any] | str | None = None,
        service_description: str | None = None,
        persistent: bool | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = _only_set_keys(
            {
                "comment_type": comment_type,
                "comment": comment,
                "host_name": host_name,
                "query": query,
                "persistent": persistent,
                "service_description": service_description,
            }
        )

        return self._create(body, "service", expect_ok)

    def _create(self, body: dict[str, Any], collection: str, expect_ok: bool) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/{collection}",
            body=body,
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        host_name: str | None = None,
        service_description: str | None = None,
        query: Mapping[str, Any] | str | None = None,
        site_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        q: Mapping[str, Any] = _only_set_keys(
            {
                "host_name": host_name,
                "service_description": service_description,
                "query": query,
                "site_id": site_id,
            }
        )

        return self._get("all", q, expect_ok)

    def get_host(
        self,
        host_name: str | None = None,
        service_description: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        query: Mapping[str, Any] = _only_set_keys(
            {"host_name": host_name, "service_description": service_description}
        )

        return self._get("host", query, expect_ok)

    def get_service(self, expect_ok: bool = True) -> Response:
        return self._get("service", None, expect_ok)

    def _get(
        self,
        collection: str,
        query: Mapping[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/{collection}",
            query_params=query if query else None,
            expect_ok=expect_ok,
        )

    def get(
        self, comment_id: str | int, site_id: str | None = None, expect_ok: bool = True
    ) -> Response:
        # TODO: Agregar el parámetro site_id: str
        qp = _only_set_keys({"site_id": site_id})
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{comment_id}",
            query_params=qp if qp else None,
            expect_ok=expect_ok,
        )


class DcdClient(RestApiClient):
    domain: Literal["dcd"] = "dcd"

    def get(self, dcd_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{dcd_id}",
            expect_ok=expect_ok,
        )

    def create(
        self,
        dcd_id: str,
        site: str,
        title: (
            str | None
        ) = None,  # Set as optional in order to run tests on missing fields behavior
        comment: str | None = None,
        documentation_url: str | None = None,
        disabled: bool | None = None,
        interval: int | None = None,
        connector_type: str | None = None,
        discover_on_creation: bool | None = None,
        no_deletion_time_after_init: int | None = None,
        validity_period: int | None = None,
        creation_rules: list[dict[str, Any]] | None = None,
        restrict_source_hosts: list[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = _only_set_keys(
            {
                "dcd_id": dcd_id,
                "title": title,
                "site": site,
                "comment": comment,
                "documentation_url": documentation_url,
                "disabled": disabled,
                "connector": _only_set_keys(
                    {
                        "connector_type": connector_type,
                        "interval": interval,
                        "discover_on_creation": discover_on_creation,
                        "no_deletion_time_after_init": no_deletion_time_after_init,
                        "validity_period": validity_period,
                        "creation_rules": creation_rules,
                        "restrict_source_hosts": restrict_source_hosts,
                    }
                ),
            }
        )

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        dcd_id: str,
        title: str,
        site: str,
        comment: str | None = None,
        documentation_url: str | None = None,
        disabled: bool | None = None,
        interval: int | None = None,
        discover_on_creation: bool | None = None,
        no_deletion_time_after_init: int | None = None,
        validity_period: int | None = None,
        creation_rules: list[dict[str, Any]] | None = None,
        exclude_time_ranges: list[dict[str, str]] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            k: v
            for k, v in {
                "dcd_id": dcd_id,
                "title": title,
                "site": site,
                "comment": comment,
                "documentation_url": documentation_url,
                "disabled": disabled,
                "interval": interval,
                "discover_on_creation": discover_on_creation,
                "no_deletion_time_after_init": no_deletion_time_after_init,
                "validity_period": validity_period,
                "creation_rules": creation_rules,
                "exclude_time_ranges": exclude_time_ranges,
            }.items()
            if v is not None
        }

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{dcd_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(self, dcd_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{dcd_id}",
            expect_ok=expect_ok,
        )


class DcdTelemetryMetricsClient(RestApiClient):
    domain: Literal["dcd_telemetry_metrics"] = "dcd_telemetry_metrics"
    default_version = APIVersion.INTERNAL

    def get(self, dcd_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{dcd_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(
        self,
        dcd_id: str,
        site: str,
        title: (
            str | None
        ) = None,  # Set as optional in order to run tests on missing fields behavior
        comment: str | None = None,
        documentation_url: str | None = None,
        disabled: bool | None = None,
        interval: int | None = None,
        connector_type: str | None = None,
        discover_on_creation: bool | None = None,
        validity_period: int | None = None,
        maximum_number_of_hosts: int | None = None,
        creation_rules: list[dict[str, Any]] | None = None,
        host_name_lookup_rules: list[dict[str, Any]] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = _only_set_keys(
            {
                "dcd_id": dcd_id,
                "title": title,
                "site": site,
                "comment": comment,
                "documentation_url": documentation_url,
                "disabled": disabled,
                "connector": _only_set_keys(
                    {
                        "connector_type": connector_type,
                        "interval": interval,
                        "discover_on_creation": discover_on_creation,
                        "validity_period": validity_period,
                        "maximum_number_of_hosts": maximum_number_of_hosts,
                        "creation_rules": creation_rules,
                        "host_name_lookup_rules": host_name_lookup_rules,
                    }
                ),
            }
        )

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(
        self,
        dcd_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{dcd_id}",
            headers=self._etag_header(dcd_id, etag),
            expect_ok=expect_ok,
        )

    def validate_host_name_template(
        self, host_name_template: str, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/validate_host_name_template/invoke",
            body={"host_name_template": host_name_template},
            expect_ok=expect_ok,
        )

    def _etag_header(
        self, dcd_id: str, etag: IF_MATCH_HEADER_OPTIONS | str
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(dcd_id).headers["ETag"]}
        return _if_match_header(etag)


class AuditLogClient(RestApiClient):
    domain: DomainType = "audit_log"

    def get_all(
        self,
        date: Any = "now",
        object_type: str | None = None,
        object_id: str | None = None,
        user_id: str | None = None,
        regexp: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        query = _only_set_keys(
            {
                "date": date,
                "object_type": object_type,
                "object_id": object_id,
                "user_id": user_id,
                "regexp": regexp,
            },
        )

        result = self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=query,
            expect_ok=expect_ok,
        )

        if expect_ok:
            result.assert_status_code(HTTPStatus.OK)

        return result

    def archive(self, expect_ok: bool = True) -> Response:
        result = self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/archive/invoke",
            expect_ok=expect_ok,
        )

        if expect_ok:
            result.assert_status_code(HTTPStatus.NO_CONTENT)

        return result


class BiPackClient(RestApiClient):
    domain: DomainType = "bi_pack"

    def get(self, pack_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{pack_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(self, pack_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{pack_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def edit(self, pack_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{pack_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(self, pack_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{pack_id}",
            expect_ok=expect_ok,
        )


class BiAggregationClient(RestApiClient):
    domain: DomainType = "bi_aggregation"

    def get(self, aggregation_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{aggregation_id}",
            expect_ok=expect_ok,
        )

    def create(self, aggregation_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{aggregation_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def edit(self, aggregation_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{aggregation_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(self, aggregation_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{aggregation_id}",
            expect_ok=expect_ok,
        )

    def get_aggregation_state_post(
        self,
        body: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/aggregation_state/invoke",
            body=body,
            expect_ok=expect_ok,
        )

    def get_aggregation_state(
        self,
        query_params: dict[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        url = f"/domain-types/{self.domain}/actions/aggregation_state/invoke"
        if query_params is not None:
            url += f"?{urllib.parse.urlencode(_only_set_keys(query_params), doseq=True)}"

        return self.request(
            "get",
            url=url,
            expect_ok=expect_ok,
        )


class BiRuleClient(RestApiClient):
    domain: DomainType = "bi_rule"

    def get(self, rule_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{rule_id}",
            expect_ok=expect_ok,
        )

    def create(self, rule_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{rule_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def edit(self, rule_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{rule_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(self, rule_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{rule_id}",
            expect_ok=expect_ok,
        )


class UserRoleClient(RestApiClient):
    domain: DomainType = "user_role"

    def get(self, role_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{role_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def clone(self, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def edit(self, role_id: str, body: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{role_id}",
            body=body,
            expect_ok=expect_ok,
        )

    def delete(self, role_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{role_id}",
            expect_ok=expect_ok,
        )


class UserMessageClient(RestApiClient):
    domain: DomainType = "user_message"
    version: APIVersion = APIVersion.UNSTABLE

    def acknowledge(self, message_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{message_id}/actions/acknowledge/invoke",
            expect_ok=expect_ok,
            api_version=self.version,
        )

    def delete(self, message_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{message_id}",
            expect_ok=expect_ok,
            api_version=self.version,
        )


class AutocompleteClient(RestApiClient):
    domain: DomainType = "autocomplete"

    def invoke(
        self,
        autocomplete_id: str,
        parameters: dict[str, Any],
        value: str = "",
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{autocomplete_id}",
            body={"value": value, "parameters": parameters},
            expect_ok=expect_ok,
        )


class SAMLConnectionClient(RestApiClient):
    domain: DomainType = "saml_connection"

    def get(self, saml_connection_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{saml_connection_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(
        self,
        saml_data: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=saml_data,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        saml_connection_id: str,
        saml_data: dict[str, Any],
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "valid_etag",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{saml_connection_id}",
            body=saml_data,
            expect_ok=expect_ok,
            headers=self._set_etag_header(saml_connection_id, etag),
        )

    def delete(
        self,
        saml_connection_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{saml_connection_id}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(saml_connection_id, etag),
        )

    def _set_etag_header(
        self,
        saml_connection_id: str,
        etag: IF_MATCH_HEADER_OPTIONS,
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(saml_connection_id).headers["ETag"]}
        return set_if_match_header(etag)


class ServiceClient(RestApiClient):
    domain: DomainType = "service"

    def get_all(
        self,
        *,
        query: dict[str, object] | None = None,
        columns: Sequence[str] | None = None,
        host_name: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            body=_only_set_keys(
                {
                    "query": query,
                    "columns": columns,
                    "host_name": host_name,
                }
            ),
        )


class ServiceDiscoveryClient(RestApiClient):
    service_discovery_domain: DomainType = "service_discovery"
    discovery_run_domain: DomainType = "discovery_run"
    service_discovery_run_domain: DomainType = "service_discovery_run"
    # `update_discovery_phase` is an action on the host object, not on a discovery domain.
    host_domain: DomainType = "host"

    def bulk_discovery(
        self,
        hostnames: Sequence[str],
        monitor_undecided_services: bool = False,
        remove_vanished_services: bool = False,
        update_service_labels: bool = False,
        update_host_labels: bool = False,
        do_full_scan: bool | None = None,
        bulk_size: int | None = None,
        ignore_errors: bool | None = None,
        follow_redirects: bool = True,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, object] = {
            "hostnames": hostnames,
            "options": {
                "monitor_undecided_services": monitor_undecided_services,
                "remove_vanished_services": remove_vanished_services,
                "update_service_labels": update_service_labels,
                "update_host_labels": update_host_labels,
            },
        }

        if do_full_scan is not None:
            body["do_full_scan"] = do_full_scan
        if bulk_size is not None:
            body["bulk_size"] = bulk_size
        if ignore_errors is not None:
            body["ignore_errors"] = ignore_errors

        return self.request(
            "post",
            url=f"/domain-types/{self.discovery_run_domain}/actions/bulk-discovery-start/invoke",
            body=body,
            expect_ok=expect_ok,
            follow_redirects=follow_redirects,
        )

    def discovery_run_status(self, id_: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.discovery_run_domain}/{id_}",
            expect_ok=expect_ok,
        )

    def start_service_discovery(
        self, host_name: str, mode: str = "refresh", expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.service_discovery_run_domain}/actions/start/invoke",
            body={"host_name": host_name, "mode": mode},
            expect_ok=expect_ok,
            follow_redirects=False,
        )

    def wait_for_service_discovery_completion(
        self, host_name: str, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.service_discovery_run_domain}/{host_name}/actions/wait-for-completion/invoke",
            expect_ok=expect_ok,
        )

    def get_service_discovery_status(self, host_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.service_discovery_run_domain}/{host_name}",
            expect_ok=expect_ok,
        )

    def update_service_phase(
        self,
        host_name: str,
        *,
        check_type: str,
        service_item: str | None,
        target_phase: str,
        api_version: APIVersion | None = None,
        expect_ok: bool = True,
    ) -> Response:
        # The body params are keyword-only on purpose: three of them are interchangeable strings
        # to a type checker, and transposing two yields a puzzling 400 rather than an error here.
        return self.request(
            "put",
            url=(f"/objects/{self.host_domain}/{host_name}/actions/update_discovery_phase/invoke"),
            body={
                "check_type": check_type,
                "service_item": service_item,
                "target_phase": target_phase,
            },
            api_version=api_version,
            expect_ok=expect_ok,
        )


class LDAPConnectionClient(RestApiClient):
    domain: DomainType = "ldap_connection"

    def get(
        self,
        ldap_connection_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{ldap_connection_id}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(
        self,
        ldap_data: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=ldap_data,
            expect_ok=expect_ok,
        )

    def delete(
        self,
        ldap_connection_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{ldap_connection_id}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(ldap_connection_id, etag),
        )

    def edit(
        self,
        ldap_connection_id: str,
        ldap_data: dict[str, Any],
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{ldap_connection_id}",
            body=ldap_data,
            expect_ok=expect_ok,
            headers=self._set_etag_header(ldap_connection_id, etag),
        )

    def _set_etag_header(
        self,
        ldap_connection_id: str,
        etag: IF_MATCH_HEADER_OPTIONS,
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(ldap_connection_id).headers["ETag"]}
        return set_if_match_header(etag)

    def test_connection(
        self,
        ldap_connection_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{ldap_connection_id}/actions/test/invoke",
            expect_ok=expect_ok,
            api_version=APIVersion.UNSTABLE,
        )


class ParentScanClient(RestApiClient):
    domain: DomainType = "parent_scan"

    def start(
        self,
        host_names: Sequence[str],
        gateway_hosts: Any,
        performance_settings: dict[str, object] | None = None,
        force_explicit_parents: bool | None = None,
        expect_ok: bool = True,  # noqa: ARG002
    ) -> Response:
        body = {
            "host_names": host_names,
            "gateway_hosts": gateway_hosts,
            "configuration": {},
            "performance": {},
        }
        if force_explicit_parents is not None:
            body["configuration"]["force_explicit_parents"] = force_explicit_parents

        if performance_settings:
            body["performance"] = performance_settings

        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/start/invoke",
            body=body,
        )


class QuickSetupClient(RestApiClient):
    domain: DomainType = "quick_setup"
    domain_stage: DomainType = "quick_setup_stage"

    def get_overview_mode_or_guided_mode(
        self,
        quick_setup_id: str,
        mode: Literal["overview", "guided"] | None = "guided",
        object_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{quick_setup_id}",
            query_params=_only_set_keys({"mode": mode, "object_id": object_id}),
            expect_ok=expect_ok,
        )

    def run_stage_action(
        self,
        quick_setup_id: str,
        stage_action_id: str,
        stages: list[dict[str, Any]],
        follow_redirects: bool = True,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{quick_setup_id}/actions/run-stage-action/invoke",
            body={
                "stages": stages,
                "stage_action_id": stage_action_id,
            },
            follow_redirects=follow_redirects,
            expect_ok=expect_ok,
        )

    def get_stage_structure(
        self,
        quick_setup_id: str,
        stage_index: int,
        object_id: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{quick_setup_id}/quick_setup_stage/{stage_index}",
            query_params=_only_set_keys(
                {
                    "object_id": object_id,
                }
            ),
            expect_ok=expect_ok,
        )

    def run_quick_setup_action(
        self,
        quick_setup_id: str,
        payload: dict[str, Any],
        follow_redirects: bool = True,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{quick_setup_id}/actions/run-action/invoke",
            body=payload,
            follow_redirects=follow_redirects,
            expect_ok=expect_ok,
        )

    def edit_quick_setup(
        self,
        quick_setup_id: str,
        payload: dict[str, Any],
        object_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{quick_setup_id}/actions/edit/invoke",
            body=payload,
            query_params={"object_id": object_id},
            expect_ok=expect_ok,
        )

    def get_stage_action_result(self, job_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/quick_setup_stage_action_result/{job_id}",
            expect_ok=expect_ok,
        )

    def get_action_result(self, job_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/quick_setup_action_result/{job_id}",
            expect_ok=expect_ok,
        )


class ConfigurationEntityClient(RestApiClient):
    domain: DomainType = "configuration_entity"

    def create_configuration_entity(
        self,
        payload: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=payload,
            expect_ok=expect_ok,
        )

    def update_configuration_entity(
        self,
        payload: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/edit-single-entity/invoke",
            body=payload,
            expect_ok=expect_ok,
        )

    def list_configuration_entities(
        self,
        entity_type: ConfigEntityType,
        entity_type_specifier: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{to_domain_type(entity_type)}/collections/{entity_type_specifier}",
            expect_ok=expect_ok,
        )

    def get_configuration_entity(
        self,
        entity_type: ConfigEntityType,
        entity_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{to_domain_type(entity_type)}/{entity_id}",
            expect_ok=expect_ok,
        )

    def get_configuration_entity_schema(
        self,
        entity_type: ConfigEntityType,
        entity_type_specifier: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/form_spec/collections/{to_domain_type(entity_type)}?entity_type_specifier={entity_type_specifier}",
            expect_ok=expect_ok,
        )


class BrokerConnectionClient(RestApiClient):
    domain: DomainType = "broker_connection"

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def get(self, connection_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{connection_id}",
            expect_ok=expect_ok,
        )

    def create(
        self,
        payload: dict[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=payload,
            expect_ok=expect_ok,
        )

    def edit(
        self,
        connection_id: str,
        payload: dict[str, Any],
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{connection_id}",
            body=payload,
            expect_ok=expect_ok,
            headers=self._set_etag_header(connection_id, etag),
        )

    def delete(
        self,
        connection_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{connection_id}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(connection_id, etag),
        )

    def _set_etag_header(
        self,
        connection_id: str,
        etag: IF_MATCH_HEADER_OPTIONS,
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(connection_id).headers["ETag"]}
        return set_if_match_header(etag)


class OtelConfigClient(RestApiClient):
    domain: DomainType = "otel_collector_config"
    receivers_domain: DomainType = "otel_collector_config_receivers"
    prom_scrapers_domain: DomainType = "otel_collector_config_prom_scrape"
    bundles_domain: DomainType = "otel_collector_config_bundles"
    default_version = APIVersion.UNSTABLE

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def get_receivers(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.receivers_domain}/collections/all",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def get_receiver(self, config_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.receivers_domain}/{config_id}",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def get_prom_scrapers(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.prom_scrapers_domain}/collections/all",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def get_prom_scraper(self, config_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.prom_scrapers_domain}/{config_id}",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=dict(payload),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_receivers(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.receivers_domain}/collections/all",
            body=dict(payload),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_prom_scrape(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.prom_scrapers_domain}/collections/all",
            body=dict(payload),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_bundle(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.bundles_domain}/collections/all",
            body=dict(payload),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_bundle(self, bundle_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.bundles_domain}/{bundle_id}",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit(self, config_id: str, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{config_id}",
            body=dict(payload),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit_receivers(
        self,
        config_id: str,
        payload: Mapping[str, Any],
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.receivers_domain}/{config_id}",
            body=dict(payload),
            headers=self._receiver_etag_header(config_id, etag),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit_prom_scrape(
        self,
        config_id: str,
        payload: Mapping[str, Any],
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.prom_scrapers_domain}/{config_id}",
            body=dict(payload),
            headers=self._prom_scrape_etag_header(config_id, etag),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete(self, config_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{config_id}",
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_receivers(
        self,
        config_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.receivers_domain}/{config_id}",
            headers=self._receiver_etag_header(config_id, etag),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_prom_scrape(
        self,
        config_id: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.prom_scrapers_domain}/{config_id}",
            headers=self._prom_scrape_etag_header(config_id, etag),
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def _receiver_etag_header(
        self, config_id: str, etag: IF_MATCH_HEADER_OPTIONS | str
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get_receiver(config_id).headers["ETag"]}
        return _if_match_header(etag)

    def _prom_scrape_etag_header(
        self, config_id: str, etag: IF_MATCH_HEADER_OPTIONS | str
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get_prom_scraper(config_id).headers["ETag"]}
        return _if_match_header(etag)


class OtelCollectorClient(RestApiClient):
    domain: DomainType = "otel_collector"
    default_version = APIVersion.INTERNAL

    def update(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "put",
            url=f"/domain-types/{self.domain}/actions/update/invoke",
            body=dict(payload),
            expect_ok=expect_ok,
        )


class BackgroundJobClient(RestApiClient):
    domain: DomainType = "background_job"

    def get(self, job_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{job_id}",
            expect_ok=expect_ok,
        )


class AcknowledgeClient(RestApiClient):
    domain: DomainType = "acknowledge"

    def remove_for_host(self, host_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={"acknowledge_type": "host", "host_name": host_name},
            expect_ok=expect_ok,
        )

    def remove_for_host_group(self, host_group_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={"acknowledge_type": "hostgroup", "hostgroup_name": host_group_name},
            expect_ok=expect_ok,
        )

    def remove_for_host_by_query(
        self, query: dict[str, object], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={"acknowledge_type": "host_by_query", "query": query},
            expect_ok=expect_ok,
        )

    def remove_for_service(
        self, host_name: str, service_description: str, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={
                "acknowledge_type": "service",
                "host_name": host_name,
                "service_description": service_description,
            },
            expect_ok=expect_ok,
        )

    def remove_for_service_group(self, service_group_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={"acknowledge_type": "servicegroup", "servicegroup_name": service_group_name},
            expect_ok=expect_ok,
        )

    def remove_for_service_by_query(
        self, query: dict[str, object], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delete/invoke",
            body={"acknowledge_type": "service_by_query", "query": query},
            expect_ok=expect_ok,
        )


class VisualFilterClient(RestApiClient):
    domain: DomainType = "visual_filter"
    default_version = APIVersion.UNSTABLE

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class VisualFilterGroupClient(RestApiClient):
    domain: DomainType = "visual_filter_group"
    default_version = APIVersion.INTERNAL

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class DashboardClient(RestApiClient):
    domain: DomainType = "dashboard"
    domain_relative: DomainType = "dashboard_relative_grid"
    domain_responsive: DomainType = "dashboard_responsive_grid"
    domain_metadata: DomainType = "dashboard_metadata"
    domain_token: DomainType = "dashboard_token"
    default_version = APIVersion.UNSTABLE

    def list_dashboard_metadata(self, all_owners: bool = False) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain_metadata}/collections/all",
            query_params={"all_owners": "true"} if all_owners else None,
            expect_ok=True,
        )

    def show_dashboard_metadata(
        self, dashboard_id: str, owner: str | None = None, expect_ok: bool = True
    ) -> Response:
        url = f"/objects/{self.domain_metadata}/{dashboard_id}"
        if owner is not None:
            url += f"?owner={owner}"
        return self.request(
            "get",
            url=url,
            expect_ok=expect_ok,
        )

    def get_relative_grid_dashboard(self, dashboard_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain_relative}/{dashboard_id}",
            expect_ok=expect_ok,
        )

    def get_responsive_grid_dashboard(self, dashboard_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain_responsive}/{dashboard_id}",
            expect_ok=expect_ok,
        )

    def create_relative_grid_dashboard(
        self, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_relative}/collections/all",
            body=payload,
            expect_ok=expect_ok,
        )

    def clone_as_relative_grid_dashboard(
        self, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_relative}/actions/clone/invoke",
            body=payload,
            expect_ok=expect_ok,
        )

    def create_responsive_grid_dashboard(
        self, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_responsive}/collections/all",
            body=payload,
            expect_ok=expect_ok,
        )

    def clone_as_responsive_grid_dashboard(
        self, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_responsive}/actions/clone/invoke",
            body=payload,
            expect_ok=expect_ok,
        )

    def clone_from_relative_grid_dashboard(
        self, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_responsive}/actions/clone_from_relative_grid/invoke",
            body=payload,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit_relative_grid_dashboard(
        self, dashboard_id: str, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain_relative}/{dashboard_id}",
            body=payload,
            expect_ok=expect_ok,
        )

    def edit_responsive_grid_dashboard(
        self, dashboard_id: str, payload: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain_responsive}/{dashboard_id}",
            body=payload,
            expect_ok=expect_ok,
        )

    def delete(self, dashboard_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{dashboard_id}",
            expect_ok=expect_ok,
        )

    def compute_widget_attributes(
        self, widget_content: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/compute-widget-attributes/invoke",
            body={
                "content": widget_content,
            },
            expect_ok=expect_ok,
        )

    def compute_widget_titles(self, widgets: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/compute-widget-titles/invoke",
            body={
                "widgets": widgets,
            },
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def compute_widget(
        self,
        action: WidgetComputeAction,
        body: dict[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/{action}/invoke",
            body=body,
            headers=headers,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_dashboard_token(self, payload: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_token}/collections/all",
            body=payload,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit_dashboard_token(self, payload: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_token}/actions/edit/invoke",
            body=payload,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def delete_dashboard_token(self, payload: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain_token}/actions/delete/invoke",
            body=payload,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )


class ConstantClient(RestApiClient):
    domain: DomainType = "constant"
    default_version = APIVersion.INTERNAL

    def get_dashboard(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/dashboard",
            expect_ok=expect_ok,
        )

    def list_data_sources(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/data_source/collections/all",
            expect_ok=expect_ok,
        )

    def list_visual_infos(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/visual_info/collections/all",
            expect_ok=expect_ok,
        )

    def list_widget_available_inventory(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/widget_available_inventory/collections/all",
            expect_ok=expect_ok,
        )


class ViewClient(RestApiClient):
    domain: DomainType = "view"
    default_version = APIVersion.INTERNAL

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class RelayClient(RestApiClient):
    domain: DomainType = "relay"

    def get(self, relay_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{relay_id}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def create(self, relay_data: dict[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=relay_data,
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def edit(
        self,
        relay_id: str,
        relay_data: dict[str, Any],
        expect_ok: bool = True,
        with_etag: bool = True,
    ) -> Response:
        headers = None
        if with_etag:
            headers = {
                "If-Match": self.get(relay_id).headers["ETag"],
                "Accept": "application/json",
            }

        return self.request(
            "put",
            url=f"/objects/{self.domain}/{relay_id}",
            body=relay_data,
            headers=headers,
            expect_ok=expect_ok,
        )

    def delete(self, relay_id: str, expect_ok: bool = True, with_etag: bool = True) -> Response:
        headers = None
        if with_etag:
            headers = {
                "If-Match": self.get(relay_id).headers["ETag"],
                "Accept": "application/json",
            }

        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{relay_id}",
            headers=headers,
            expect_ok=expect_ok,
        )

    def create_with_token(
        self, token: str, relay_data: dict[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=relay_data,
            headers={"Authorization": f"CMK-TOKEN {token}"},
            expect_ok=expect_ok,
            api_version=APIVersion.INTERNAL,
        )

    def create_registration_token(
        self, body: dict[str, Any] | None = None, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/relay_registration_token/collections/all",
            body=body or {},
            expect_ok=expect_ok,
        )


class DataBackendClient(RestApiClient):
    domain: DomainType = "data_backend"
    default_version = APIVersion.INTERNAL

    def update(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "patch",
            url=f"/domain-types/{self.domain}/actions/update/invoke",
            body=dict(payload),
            expect_ok=expect_ok,
        )

    def get_status(self, site_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/get/invoke",
            query_params={"site_id": site_id},
            expect_ok=expect_ok,
            api_version=APIVersion.UNSTABLE,
        )

    def update_feature_locations(
        self, payload: Mapping[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "patch",
            url=f"/domain-types/{self.domain}/actions/update_feature_locations/invoke",
            body=dict(payload),
            expect_ok=expect_ok,
        )

    def test_central_connection(
        self, payload: Mapping[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/test_central_connection/invoke",
            body=dict(payload),
            expect_ok=expect_ok,
        )

    def show_central_connection_test(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/actions/show_central_connection_test/invoke",
            expect_ok=expect_ok,
        )

    def abort_central_connection_test(self, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/abort_central_connection_test/invoke",
            expect_ok=expect_ok,
        )

    def show_implied_changes(self, payload: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/show_implied_changes/invoke",
            body=dict(payload),
            expect_ok=expect_ok,
        )


class TelemetryMetricsClient(RestApiClient):
    domain: DomainType = "telemetry_metrics"
    default_version = APIVersion.INTERNAL

    def names_with_types(self, value: str | None = None, expect_ok: bool = True) -> Response:
        body: dict[str, Any] = {} if value is None else {"value": value}
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/names_with_types/invoke",
            body=body,
            expect_ok=expect_ok,
        )


class SyntheticMonitoringClient(RestApiClient):
    domain: DomainType = "synthetic_test_execution"
    default_version = APIVersion.INTERNAL

    def list_buckets(self, body: Mapping[str, object], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/list_buckets/invoke",
            body=dict(body),
            expect_ok=expect_ok,
        )

    def list_executions(self, body: Mapping[str, object], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/list/invoke",
            body=dict(body),
            expect_ok=expect_ok,
        )

    def list_labels(self, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/list_labels/invoke",
            expect_ok=expect_ok,
        )

    def show_execution(
        self,
        execution_id: str,
        site_id: str,
        host_name: str,
        service_description: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{execution_id}",
            query_params={
                "site_id": site_id,
                "host_name": host_name,
                "service_description": service_description,
            },
            expect_ok=expect_ok,
        )


class SyntheticMonitoringExplorerPresetClient(RestApiClient):
    domain: DomainType = "synthetic_monitoring_explorer_preset"
    default_version = APIVersion.INTERNAL

    def create(self, body: Mapping[str, object], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=dict(body),
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get", url=f"/domain-types/{self.domain}/collections/all", expect_ok=expect_ok
        )

    def update(
        self, preset_id: str, body: Mapping[str, object], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "put", url=f"/objects/{self.domain}/{preset_id}", body=dict(body), expect_ok=expect_ok
        )

    def delete(self, preset_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete", url=f"/objects/{self.domain}/{preset_id}", expect_ok=expect_ok
        )


class CustomServiceClient(RestApiClient):
    domain: DomainType = "custom_service"
    default_version = APIVersion.UNSTABLE

    def create(
        self,
        configuration_name: str,
        host_assignment: Mapping[str, Any],
        configuration: Mapping[str, Any],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body={
                "configuration_name": configuration_name,
                "host_assignment": dict(host_assignment),
                "configuration": dict(configuration),
            },
            expect_ok=expect_ok,
        )

    def resolve_host_name_template(
        self, body: Mapping[str, object], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/resolve_host_name_template/invoke",
            body=dict(body),
            expect_ok=expect_ok,
        )

    def show_opentelemetry_data(
        self, host_names: Sequence[str], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/opentelemetry_data/invoke",
            body={"host_names": list(host_names)},
            expect_ok=expect_ok,
        )

    def get(self, configuration_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{configuration_name}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        configuration_name: str,
        host_assignment: Mapping[str, Any],
        configuration: Mapping[str, Any],
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{configuration_name}",
            body={
                "host_assignment": dict(host_assignment),
                "configuration": dict(configuration),
            },
            headers=self._etag_header(configuration_name, etag),
            expect_ok=expect_ok,
        )

    def _etag_header(
        self, configuration_name: str, etag: IF_MATCH_HEADER_OPTIONS | str
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(configuration_name).headers["ETag"]}
        return _if_match_header(etag)

    def delete(self, configuration_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{configuration_name}",
            expect_ok=expect_ok,
        )

    def template_attributes(
        self, metric_step: Mapping[str, Any], expect_ok: bool = True
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/template_attributes/invoke",
            body=dict(metric_step),
            expect_ok=expect_ok,
        )


class AlertClient(RestApiClient):
    domain: DomainType = "telemetry_alert"
    default_version = APIVersion.UNSTABLE

    def create(
        self,
        configuration_name: str,
        alert_name: str,
        service_match: Mapping[str, Any],
        conditions: Mapping[str, Any] | None = None,
        thresholds: Mapping[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        body: dict[str, Any] = {
            "configuration_name": configuration_name,
            "alert_name": alert_name,
            "service_match": dict(service_match),
        }
        if conditions is not None:
            body["conditions"] = dict(conditions)
        if thresholds is not None:
            body["thresholds"] = dict(thresholds)
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=body,
            expect_ok=expect_ok,
        )

    def get(self, configuration_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{configuration_name}",
            expect_ok=expect_ok,
        )

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def delete(self, configuration_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{configuration_name}",
            expect_ok=expect_ok,
        )

    def edit(
        self,
        configuration_name: str,
        body: Mapping[str, Any],
        etag: IF_MATCH_HEADER_OPTIONS | str = "star",
        expect_ok: bool = True,
    ) -> Response:
        """Send the body as it is, so a test can send fields the endpoint does not take."""
        headers: Mapping[str, str] | None
        if etag == "valid_etag":
            headers = {"If-Match": self.get(configuration_name).headers["ETag"]}
        else:
            headers = _if_match_header(etag)
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{configuration_name}",
            body=dict(body),
            headers=headers,
            expect_ok=expect_ok,
        )

    def preview_data(
        self,
        service_match: Mapping[str, Any],
        requested_time_range: Mapping[str, int],
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/preview_data/invoke",
            body={
                "service_match": dict(service_match),
                "requested_time_range": dict(requested_time_range),
            },
            expect_ok=expect_ok,
        )

    def search_services(
        self,
        service_match: Mapping[str, Any],
        conditions: Mapping[str, Any] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/search_services/invoke",
            body={
                "service_match": dict(service_match),
                **({} if conditions is None else {"conditions": dict(conditions)}),
            },
            expect_ok=expect_ok,
        )


class PagetypeTopicClient(RestApiClient):
    domain: DomainType = "pagetype_topic"
    default_version = APIVersion.INTERNAL

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )


class GlobalSettingClient(RestApiClient):
    """Client for the global settings endpoints, which also serve Event Console settings."""

    domain: DomainType = "global_setting"
    default_version = APIVersion.INTERNAL

    def get(self, varname: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{varname}",
            expect_ok=expect_ok,
        )

    def update(
        self,
        varname: str,
        value: Any,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/{self.domain}/{varname}",
            body={"value": value},
            expect_ok=expect_ok,
            headers=self._set_etag_header(varname, etag),
        )

    def delete(
        self,
        varname: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/{self.domain}/{varname}",
            expect_ok=expect_ok,
            headers=self._set_etag_header(varname, etag),
        )

    def get_site(self, site_id: str, varname: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/site_connection/{site_id}/{self.domain}/{varname}",
            expect_ok=expect_ok,
        )

    def update_site(
        self,
        site_id: str,
        varname: str,
        value: Any,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "put",
            url=f"/objects/site_connection/{site_id}/{self.domain}/{varname}",
            body={"value": value},
            expect_ok=expect_ok,
            headers=self._set_site_etag_header(site_id, varname, etag),
        )

    def delete_site(
        self,
        site_id: str,
        varname: str,
        expect_ok: bool = True,
        etag: IF_MATCH_HEADER_OPTIONS = "star",
    ) -> Response:
        return self.request(
            "delete",
            url=f"/objects/site_connection/{site_id}/{self.domain}/{varname}",
            expect_ok=expect_ok,
            headers=self._set_site_etag_header(site_id, varname, etag),
        )

    def _set_etag_header(
        self, varname: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get(varname).headers["ETag"]}
        return set_if_match_header(etag)

    def _set_site_etag_header(
        self, site_id: str, varname: str, etag: IF_MATCH_HEADER_OPTIONS
    ) -> Mapping[str, str] | None:
        if etag == "valid_etag":
            return {"If-Match": self.get_site(site_id, varname).headers["ETag"]}
        return set_if_match_header(etag)


class JavascriptCrashReportClient(RestApiClient):
    domain: DomainType = "javascript_crash_report"
    default_version = APIVersion.INTERNAL

    def create(self, body: Mapping[str, Any], expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/collections/all",
            body=dict(body),
            expect_ok=expect_ok,
        )


class GuiSessionClient(RestApiClient):
    domain: DomainType = "gui_session"
    default_version = APIVersion.INTERNAL

    def identify(
        self,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/identify/invoke",
            body=dict(body),
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
        )

    def delegate(
        self,
        body: Mapping[str, Any],
        headers: Mapping[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url=f"/domain-types/{self.domain}/actions/delegate/invoke",
            body=dict(body),
            headers=dict(headers) if headers else None,
            expect_ok=expect_ok,
        )


class IconClient(RestApiClient):
    domain: DomainType = "icon"
    default_version = APIVersion.INTERNAL

    def get_all(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
        )

    def get_all_emblems(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url="/domain-types/icon_emblem/collections/all",
            expect_ok=expect_ok,
        )

    def get_all_categories(self, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url="/domain-types/icon_category/collections/all",
            expect_ok=expect_ok,
        )


class HistoricalEventConsole(RestApiClient):
    domain: DomainType = "historical_event"
    default_version = APIVersion.UNSTABLE

    def get(
        self,
        event_id: str,
        site_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{event_id}?site_id={site_id}",
            expect_ok=expect_ok,
        )

    def get_all(
        self,
        *,
        site_id: str | None = None,
        event_ids: Sequence[int] | None = None,
        host: str | None = None,
        application: str | None = None,
        state: Literal["warning", "ok", "critical", "unknown"] | None = None,
        phase: Literal["open", "ack", "closed", "delayed", "counting"] | None = None,
        query: str | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            expect_ok=expect_ok,
            query_params=_only_set_keys(
                {
                    "event_ids": event_ids,
                    "query": query,
                    "host": host,
                    "application": application,
                    "state": state,
                    "phase": phase,
                    "site_id": site_id,
                }
            ),
        )


class HostAvailabilityClient(RestApiClient):
    domain: DomainType = "host_availability"
    default_version = APIVersion.UNSTABLE

    def list_all(
        self,
        time_range_from: str,
        time_range_until: str,
        site_id: str | None = None,
        log_row_limit: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=_only_set_keys(
                {
                    "time_range_from": time_range_from,
                    "time_range_until": time_range_until,
                    "log_row_limit": log_row_limit,
                    "site_id": site_id,
                }
            ),
            expect_ok=expect_ok,
        )

    def get(
        self,
        host_name: str,
        time_range_from: str,
        time_range_until: str,
        site_id: str | None = None,
        log_row_limit: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/{self.domain}/{host_name}",
            query_params=_only_set_keys(
                {
                    "time_range_from": time_range_from,
                    "time_range_until": time_range_until,
                    "log_row_limit": log_row_limit,
                    "site_id": site_id,
                }
            ),
            expect_ok=expect_ok,
        )


class ServiceAvailabilityClient(RestApiClient):
    domain: DomainType = "service_availability"
    default_version = APIVersion.UNSTABLE

    def list_all(
        self,
        time_range_from: str,
        time_range_until: str,
        site_id: str | None = None,
        host_name: str | None = None,
        log_row_limit: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=_only_set_keys(
                {
                    "site_id": site_id,
                    "host_name": host_name,
                    "time_range_from": time_range_from,
                    "time_range_until": time_range_until,
                    "log_row_limit": log_row_limit,
                }
            ),
            expect_ok=expect_ok,
        )

    def get(
        self,
        host_name: str,
        service_name: str,
        time_range_from: str,
        time_range_until: str,
        site_id: str | None = None,
        log_row_limit: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/host/{host_name}/service_availability",
            query_params=_only_set_keys(
                {
                    "service_name": service_name,
                    "time_range_from": time_range_from,
                    "time_range_until": time_range_until,
                    "log_row_limit": log_row_limit,
                    "site_id": site_id,
                }
            ),
            expect_ok=expect_ok,
        )


class RuleSchemaClient(RestApiClient):
    domain: DomainType = "rule_schema"
    default_version = APIVersion.UNSTABLE

    def list(
        self,
        *,
        kind: list[str] | None = None,
        include_deprecated: bool | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/domain-types/{self.domain}/collections/all",
            query_params=_only_set_keys({"kind": kind, "include_deprecated": include_deprecated}),
            expect_ok=expect_ok,
        )

    def get(self, ruleset_name: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get", url=f"/objects/{self.domain}/{ruleset_name}", expect_ok=expect_ok
        )

    def convert(self, ruleset_name: str, value: object, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{ruleset_name}/actions/convert/invoke",
            body={"value": value},
            expect_ok=expect_ok,
        )

    def validate(self, ruleset_name: str, value_raw: str, expect_ok: bool = True) -> Response:
        return self.request(
            "post",
            url=f"/objects/{self.domain}/{ruleset_name}/actions/validate/invoke",
            body={"value_raw": value_raw},
            expect_ok=expect_ok,
        )


class HostRelationDetectionClient(RestApiClient):
    default_version = APIVersion.INTERNAL

    def suggest(
        self,
        words: list[str] | None = None,
        values: list[dict[str, str]] | None = None,
        look_in: list[str] | None = None,
        scope: dict[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/host_relation_detection/actions/suggest/invoke",
            body={
                "words": words or [],
                "values": values or [],
                "look_in": ["names", "values"] if look_in is None else look_in,
                **({} if scope is None else {"scope": scope}),
            },
            expect_ok=expect_ok,
        )

    def scan(
        self,
        findings: list[dict[str, object]] | None = None,
        scope: dict[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/host_relation_detection/actions/scan/invoke",
            body={
                "findings": (
                    [{"id": "word:ilo", "kind": "management", "words": ["ilo", "bmc"]}]
                    if findings is None
                    else findings
                ),
                **({} if scope is None else {"scope": scope}),
            },
            expect_ok=expect_ok,
        )

    def accept(
        self,
        scan_id: str,
        findings: list[str],
        excluded: list[str] | None = None,
        answers: dict[str, str] | None = None,
        resolutions: dict[str, str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/domain-types/host_relation_detection/actions/accept/invoke",
            body={
                "scan_id": scan_id,
                "findings": findings,
                "excluded": excluded or [],
                "answers": answers or {},
                "resolutions": resolutions or {},
            },
            expect_ok=expect_ok,
        )

    def show(self, job_id: str, expect_ok: bool = True) -> Response:
        return self.request(
            "get",
            url=f"/objects/host_relation_detection/{job_id}",
            expect_ok=expect_ok,
        )

    def rows(
        self, job_id: str, query: Mapping[str, str | int] | None = None, expect_ok: bool = True
    ) -> Response:
        return self.request(
            "get",
            url=f"/objects/host_relation_detection/{job_id}/collections/rows"
            + (f"?{urllib.parse.urlencode(query)}" if query else ""),
            expect_ok=expect_ok,
        )


class MonitorHostsClient(RestApiClient):
    default_version = APIVersion.INTERNAL

    def get(
        self,
        hostname: str,
        site_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/monitor/hosts/{hostname}",
            query_params={"site_id": site_id},
            expect_ok=expect_ok,
        )

    def get_events(
        self,
        hostname: str,
        site_id: str,
        service_name: str | None = None,
        time_window_days: int | None = None,
        limit: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/monitor/hosts/{hostname}/events",
            query_params={
                "site_id": site_id,
                **_only_set_keys(
                    {
                        "service_name": service_name,
                        "time_window_days": time_window_days,
                        "limit": limit,
                    }
                ),
            },
            expect_ok=expect_ok,
        )

    def list_all(
        self,
        limit: int | None,
        q: str | None = None,
        sort: list[str] | None = None,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        # ``limit`` is always sent (including an explicit ``None``), not routed through
        # ``_only_set_keys`` which would drop the ``None``.
        return self.request(
            "post",
            url="/monitor/hosts",
            body={
                "limit": limit,
                **_only_set_keys(
                    {
                        "q": q,
                        "sort": sort,
                        "filter": filters,
                        "fields": fields,
                    }
                ),
            },
            expect_ok=expect_ok,
        )

    def list_host_services(
        self,
        hostname: str,
        site_id: str,
        limit: int | None,
        sort: list[str] | None = None,
        filters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        expect_ok: bool = True,
    ) -> Response:
        # ``limit`` is always sent (including an explicit ``None``), not routed through
        # ``_only_set_keys`` which would drop the ``None``.
        return self.request(
            "post",
            url=f"/monitor/hosts/{hostname}/services",
            query_params={"site_id": site_id},
            body={
                "limit": limit,
                **_only_set_keys({"sort": sort, "filter": filters, "fields": fields}),
            },
            expect_ok=expect_ok,
        )

    def get_service_overview(
        self,
        hostname: str,
        site_id: str,
        service_name: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/monitor/hosts/{hostname}/service",
            query_params={"site_id": site_id, "service_name": service_name},
            expect_ok=expect_ok,
        )

    def action_menu(
        self,
        hostname: str,
        site_id: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "get",
            url=f"/monitor/hosts/{hostname}/action_menu",
            query_params={"site_id": site_id},
            expect_ok=expect_ok,
        )

    def service_action_menu(
        self,
        hostname: str,
        site_id: str,
        service_name: str,
        expect_ok: bool = True,
        include_setup_links: bool | None = None,
    ) -> Response:
        query_params = {"site_id": site_id, "service_name": service_name}
        if include_setup_links is not None:
            query_params["include_setup_links"] = str(include_setup_links).lower()
        return self.request(
            "get",
            url=f"/monitor/hosts/{hostname}/service/action_menu",
            query_params=query_params,
            expect_ok=expect_ok,
        )

    def reschedule(
        self,
        hosts: list[dict[str, str]],
        spread_minutes: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/monitor/hosts/actions/reschedule",
            body=_only_set_keys(
                {
                    "hosts": hosts,
                    "spread_minutes": spread_minutes,
                }
            ),
            expect_ok=expect_ok,
        )

    def reschedule_services(
        self,
        services: list[dict[str, str]],
        spread_minutes: int | None = None,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/monitor/services/actions/reschedule",
            body=_only_set_keys(
                {
                    "services": services,
                    "spread_minutes": spread_minutes,
                }
            ),
            expect_ok=expect_ok,
        )

    def acknowledge_services(
        self,
        services: list[dict[str, str]],
        comment: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/monitor/services/actions/acknowledge",
            body={"services": services, "comment": comment},
            expect_ok=expect_ok,
        )

    def schedule_service_downtime(
        self,
        services: list[dict[str, str]],
        comment: str,
        start_time: str,
        end_time: str,
        expect_ok: bool = True,
    ) -> Response:
        return self.request(
            "post",
            url="/monitor/services/actions/schedule_downtime",
            body={
                "services": services,
                "comment": comment,
                "start_time": start_time,
                "end_time": end_time,
            },
            expect_ok=expect_ok,
        )


class DisabledEndpointStubClient(RestApiClient):
    """Test-only client for verifying the disabled_endpoint mechanism returns 403."""

    def get_legacy(self, expect_ok: bool = True) -> Response:
        return self.request("get", "/test-disabled-legacy-stub", expect_ok=expect_ok)

    def get_versioned(self, expect_ok: bool = True) -> Response:
        return self.request("get", "/test-disabled-versioned-stub", expect_ok=expect_ok)


@dataclasses.dataclass
class ClientRegistry:
    """Overall client registry for all available endpoint family clients.

    Guidelines for individual clients:
        1) Keep in mind that this is a test client rather than a user client.
        This implies that not all fields must be made available as function arguments. This
        applies especially to nested fields where a top-level dict definition should be enough.
        Take a look at the 'performance_settings' of the ParentScan.start method.

    """

    ConfigurationEntity: ConfigurationEntityClient
    Licensing: LicensingClient
    ActivateChanges: ActivateChangesClient
    User: UserClient
    HostConfig: HostConfigClient
    Host: HostClient
    Folder: FolderClient
    AuxTag: AuxTagClient
    TimePeriod: TimePeriodClient
    GraphTimerange: GraphTimerangeClient
    Graph: GraphClient
    CustomGraph: CustomGraphClient
    MasterControl: MasterControlClient
    Rule: RuleClient
    Ruleset: RulesetClient
    HostTagGroup: HostTagGroupClient
    CustomHostAttr: CustomHostAttrClient
    Password: PasswordClient
    Maps: MapsClient
    Customer: CustomerClient
    Agent: AgentClient
    AgentDeploymentInternal: AgentDeploymentInternalClient
    AgentDeploymentForwarded: AgentDeploymentForwardedClient
    AgentUpdaterUsage: AgentUpdaterUsageClient
    Downtime: DowntimeClient
    HostGroup: HostGroupClient
    ServiceGroup: ServiceGroupClient
    ContactGroup: ContactGroupClient
    SiteManagement: SiteManagementClient
    RuleNotification: RuleNotificationClient
    Comment: CommentClient
    EventConsole: EventConsoleClient
    Dcd: DcdClient
    DcdTelemetryMetrics: DcdTelemetryMetricsClient
    AuditLog: AuditLogClient
    BiPack: BiPackClient
    BiAggregation: BiAggregationClient
    BiRule: BiRuleClient
    UserRole: UserRoleClient
    UserMessage: UserMessageClient
    AutoComplete: AutocompleteClient
    Service: ServiceClient
    ServiceDiscovery: ServiceDiscoveryClient
    LdapConnection: LDAPConnectionClient
    SamlConnection: SAMLConnectionClient
    SidebarElement: SidebarElementClient
    ParentScan: ParentScanClient
    QuickSetup: QuickSetupClient
    BrokerConnection: BrokerConnectionClient
    BackgroundJob: BackgroundJobClient
    Acknowledge: AcknowledgeClient
    OtelConfigClient: OtelConfigClient
    OtelCollectorClient: OtelCollectorClient
    VisualFilterClient: VisualFilterClient
    VisualFilterGroupClient: VisualFilterGroupClient
    DashboardClient: DashboardClient
    ConstantClient: ConstantClient
    ViewClient: ViewClient
    RelayClient: RelayClient
    DataBackendClient: DataBackendClient
    TelemetryMetricsClient: TelemetryMetricsClient
    PagetypeTopicClient: PagetypeTopicClient
    IconClient: IconClient
    GlobalSetting: GlobalSettingClient
    JavascriptCrashReport: JavascriptCrashReportClient
    GuiSession: GuiSessionClient
    HistoricalEventConsole: HistoricalEventConsole
    HostAvailability: HostAvailabilityClient
    ServiceAvailability: ServiceAvailabilityClient
    DisabledEndpointStub: DisabledEndpointStubClient
    HostRelationDetection: HostRelationDetectionClient
    RuleSchema: RuleSchemaClient
    MonitorHosts: MonitorHostsClient
    CustomService: CustomServiceClient
    Alert: AlertClient
    SyntheticMonitoring: SyntheticMonitoringClient
    SyntheticMonitoringExplorerPreset: SyntheticMonitoringExplorerPresetClient


def get_client_registry(request_handler: RequestHandler, url_prefix: str) -> ClientRegistry:
    return ClientRegistry(
        ConfigurationEntity=ConfigurationEntityClient(request_handler, url_prefix),
        Licensing=LicensingClient(request_handler, url_prefix),
        ActivateChanges=ActivateChangesClient(request_handler, url_prefix),
        User=UserClient(request_handler, url_prefix),
        HostConfig=HostConfigClient(request_handler, url_prefix),
        Host=HostClient(request_handler, url_prefix),
        Folder=FolderClient(request_handler, url_prefix),
        GraphTimerange=GraphTimerangeClient(request_handler, url_prefix),
        Graph=GraphClient(request_handler, url_prefix),
        CustomGraph=CustomGraphClient(request_handler, url_prefix),
        MasterControl=MasterControlClient(request_handler, url_prefix),
        AuxTag=AuxTagClient(request_handler, url_prefix),
        TimePeriod=TimePeriodClient(request_handler, url_prefix),
        Rule=RuleClient(request_handler, url_prefix),
        Ruleset=RulesetClient(request_handler, url_prefix),
        HostTagGroup=HostTagGroupClient(request_handler, url_prefix),
        CustomHostAttr=CustomHostAttrClient(request_handler, url_prefix),
        Password=PasswordClient(request_handler, url_prefix),
        Maps=MapsClient(request_handler, url_prefix),
        Customer=CustomerClient(request_handler, url_prefix),
        Agent=AgentClient(request_handler, url_prefix),
        AgentDeploymentInternal=AgentDeploymentInternalClient(request_handler, url_prefix),
        AgentDeploymentForwarded=AgentDeploymentForwardedClient(request_handler, url_prefix),
        AgentUpdaterUsage=AgentUpdaterUsageClient(request_handler, url_prefix),
        Downtime=DowntimeClient(request_handler, url_prefix),
        HostGroup=HostGroupClient(request_handler, url_prefix),
        ServiceGroup=ServiceGroupClient(request_handler, url_prefix),
        ContactGroup=ContactGroupClient(request_handler, url_prefix),
        SiteManagement=SiteManagementClient(request_handler, url_prefix),
        RuleNotification=RuleNotificationClient(request_handler, url_prefix),
        Comment=CommentClient(request_handler, url_prefix),
        EventConsole=EventConsoleClient(request_handler, url_prefix),
        Dcd=DcdClient(request_handler, url_prefix),
        DcdTelemetryMetrics=DcdTelemetryMetricsClient(request_handler, url_prefix),
        AuditLog=AuditLogClient(request_handler, url_prefix),
        BiPack=BiPackClient(request_handler, url_prefix),
        BiAggregation=BiAggregationClient(request_handler, url_prefix),
        BiRule=BiRuleClient(request_handler, url_prefix),
        UserRole=UserRoleClient(request_handler, url_prefix),
        UserMessage=UserMessageClient(request_handler, url_prefix),
        AutoComplete=AutocompleteClient(request_handler, url_prefix),
        Service=ServiceClient(request_handler, url_prefix),
        ServiceDiscovery=ServiceDiscoveryClient(request_handler, url_prefix),
        LdapConnection=LDAPConnectionClient(request_handler, url_prefix),
        ParentScan=ParentScanClient(request_handler, url_prefix),
        SamlConnection=SAMLConnectionClient(request_handler, url_prefix),
        QuickSetup=QuickSetupClient(request_handler, url_prefix),
        BrokerConnection=BrokerConnectionClient(request_handler, url_prefix),
        BackgroundJob=BackgroundJobClient(request_handler, url_prefix),
        Acknowledge=AcknowledgeClient(request_handler, url_prefix),
        OtelConfigClient=OtelConfigClient(request_handler, url_prefix),
        OtelCollectorClient=OtelCollectorClient(request_handler, url_prefix),
        VisualFilterClient=VisualFilterClient(request_handler, url_prefix),
        VisualFilterGroupClient=VisualFilterGroupClient(request_handler, url_prefix),
        DashboardClient=DashboardClient(request_handler, url_prefix),
        ConstantClient=ConstantClient(request_handler, url_prefix),
        ViewClient=ViewClient(request_handler, url_prefix),
        RelayClient=RelayClient(request_handler, url_prefix),
        SidebarElement=SidebarElementClient(request_handler, url_prefix),
        DataBackendClient=DataBackendClient(request_handler, url_prefix),
        TelemetryMetricsClient=TelemetryMetricsClient(request_handler, url_prefix),
        PagetypeTopicClient=PagetypeTopicClient(request_handler, url_prefix),
        IconClient=IconClient(request_handler, url_prefix),
        GlobalSetting=GlobalSettingClient(request_handler, url_prefix),
        JavascriptCrashReport=JavascriptCrashReportClient(request_handler, url_prefix),
        GuiSession=GuiSessionClient(request_handler, url_prefix),
        HistoricalEventConsole=HistoricalEventConsole(request_handler, url_prefix),
        HostAvailability=HostAvailabilityClient(request_handler, url_prefix),
        ServiceAvailability=ServiceAvailabilityClient(request_handler, url_prefix),
        DisabledEndpointStub=DisabledEndpointStubClient(request_handler, url_prefix),
        HostRelationDetection=HostRelationDetectionClient(request_handler, url_prefix),
        RuleSchema=RuleSchemaClient(request_handler, url_prefix),
        MonitorHosts=MonitorHostsClient(request_handler, url_prefix),
        CustomService=CustomServiceClient(request_handler, url_prefix),
        Alert=AlertClient(request_handler, url_prefix),
        SyntheticMonitoring=SyntheticMonitoringClient(request_handler, url_prefix),
        SyntheticMonitoringExplorerPreset=SyntheticMonitoringExplorerPresetClient(
            request_handler, url_prefix
        ),
    )
