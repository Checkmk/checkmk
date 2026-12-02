#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"
# mypy: disable-error-code="no-any-return"


import http.client
import json
import logging
import threading
import traceback
import urllib.parse
from collections.abc import Callable, Mapping
from datetime import datetime, UTC
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal, NotRequired, override, TYPE_CHECKING, TypedDict
from wsgiref.types import StartResponse, WSGIApplication, WSGIEnvironment

from apispec.yaml_utils import dict_to_yaml
from flask import g, send_from_directory
from werkzeug.exceptions import BadRequest, HTTPException, NotFound
from werkzeug.routing import Map, Rule, Submount

import cmk.ccc.version as cmk_version
import cmk.ccc.version_info as cmk_version_info
from cmk import trace
from cmk.ccc import fileio, store
from cmk.ccc.exceptions import MKException, MKGeneralException
from cmk.ccc.site import omd_site, SiteId
from cmk.crash import (
    ABCCrashReport,
    CrashReportStore,
    make_crash_report_base_path,
    normalize_crash_time,
)
from cmk.crypto import MKCryptoException
from cmk.gui import session
from cmk.gui.config import active_config
from cmk.gui.exceptions import (
    MKAuthException,
    MKHTTPException,
    MKUnauthenticatedException,
    MKUserError,
)
from cmk.gui.http import request, Response
from cmk.gui.logged_in import LoggedInNobody, LoggedInRemoteSite, LoggedInSuperUser, user
from cmk.gui.openapi.framework import ApiContext, RawRequestData
from cmk.gui.openapi.framework.api_config import APIVersion
from cmk.gui.openapi.framework.handler import handle_endpoint_request
from cmk.gui.openapi.framework.model.headers import (
    HEADER_CHECKMK_EDITION,
    HEADER_CHECKMK_VERSION,
)
from cmk.gui.openapi.framework.registry import EndpointDefinition
from cmk.gui.openapi.restful_objects import Endpoint
from cmk.gui.openapi.restful_objects.utils import format_to_routing_path
from cmk.gui.openapi.restful_objects.validators import PermissionValidator
from cmk.gui.openapi.spec.utils import spec_path
from cmk.gui.openapi.utils import (
    EXT,
    GeneralRestAPIException,
    problem,
    ProblemException,
    RestAPIForbiddenException,
    RestAPIPermissionException,
    RestAPIRequestGeneralException,
    RestAPIResponseGeneralException,
)
from cmk.gui.openapi.versioned_endpoint_map import discover_endpoints
from cmk.gui.site_config import enabled_sites
from cmk.gui.token_auth import (
    AuthToken,
    MKTokenExpiredOrRevokedException,
    MKUnknownTokenException,
    parse_token_and_validate,
)
from cmk.gui.watolib.activate_changes import update_config_generation
from cmk.gui.watolib.git import do_git_commit
from cmk.gui.wsgi.applications.utils import AbstractWSGIApp
from cmk.gui.wsgi.wrappers import ParameterDict
from cmk.livestatus_client import LivestatusTestingError
from cmk.utils import paths

if TYPE_CHECKING:
    from cmk.gui.http import HTTPMethod
    from cmk.gui.openapi.restful_objects.type_defs import EndpointTarget
    from cmk.gui.wsgi.type_defs import WSGIResponse

tracer = trace.get_tracer()


def _serialize_crash_time(raw_time: object) -> dict[str, object]:
    """Serialize the crash time field to a dict with ISO timestamps."""
    occ = normalize_crash_time(raw_time)
    return {
        "first_seen": datetime.fromtimestamp(occ["first_seen"], UTC).isoformat(),
        "last_seen": datetime.fromtimestamp(occ["last_seen"], UTC).isoformat(),
        "count": occ["count"],
    }


ARGS_KEY = "CHECK_MK_REST_API_ARGS"

logger = logging.getLogger("cmk.gui.wsgi.rest_api")

EXCEPTION_STATUS: dict[type[Exception], int] = {
    MKUserError: HTTPStatus.BAD_REQUEST,
}

PathArgs = Mapping[str, Any]

type EndpointIdent = str


def crash_report_response(exc: Exception) -> WSGIApplication:
    site = omd_site()
    details = RestAPIDetails(
        crash_report_url={},
        request_info=RequestInfo(
            method="missing",
            data_received="missing",
            headers={"accept": "missing", "content_type": "missing"},
        ),
        check_mk_info={},
    )

    if isinstance(exc, GeneralRestAPIException):
        details["rest_api_exception"] = RestAPIException(
            description=exc.description,
            detail=exc.detail,
            ext=exc.ext,
            fields=exc.fields,
        )

    details["request_info"] = RequestInfo(
        method=request.environ["REQUEST_METHOD"],
        data_received=request.json if request.data else "",
        headers={
            "accept": request.environ.get("HTTP_ACCEPT", "missing"),
            "content_type": request.environ.get("CONTENT_TYPE", "missing"),
        },
    )

    details["check_mk_info"] = {
        "site": site,
        "check_mk_user": {
            "user_id": user.id,
            "user_roles": user.role_ids,
            "authorized_sites": list(
                user.authorized_sites(unfiltered_sites=enabled_sites(active_config.sites))
            ),
        },
    }

    crash = APICrashReport(
        crash_report_base_path=make_crash_report_base_path(paths.omd_root),
        crash_info=APICrashReport.make_crash_info(
            cmk_version_info.get_general_version_infos(paths.omd_root), details
        ),
    )
    CrashReportStore().save(crash)
    # NOTE: We are always called from within an exception handler (hopefully!), but ruff can't
    # determine this statically.
    logger.exception(  # noqa: LOG004
        "Unhandled exception (Crash-ID: %(crash_id)s)", {"crash_id": crash.ident_to_text()}
    )

    query_string = urllib.parse.urlencode(
        [
            ("crash_id", (crash.ident_to_text())),
            ("site", site),
        ]
    )
    crash.crash_info["details"]["crash_report_url"] = {
        "href": f"{request.host_url}{site}/check_mk/crash.py?{query_string}",
        "method": "get",
        "rel": "cmk/crash-report",
        "type": "text/html",
    }

    del crash.crash_info["exc_traceback"]

    crash_msg = (
        exc.description
        if isinstance(exc, GeneralRestAPIException)
        else crash.crash_info["exc_value"]
    )

    ext_info = EXT({"id": crash.crash_info["id"]})
    if user.may("general.see_crash_reports"):
        crash.crash_info["exc_traceback"] = traceback.format_exc().split("\n")  # type: ignore[typeddict-item]
        ext_info = EXT(
            {
                **crash.crash_info,
                "occurrences": (occurrences := _serialize_crash_time(crash.crash_info["time"])),
                "time": occurrences["last_seen"],
            }
        )

    return problem(
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        title="Internal Server Error",
        detail=f"{crash.crash_info['exc_type']}: {crash_msg}. Crash report generated. Please submit.",
        ext=ext_info,
    )


def _add_checkmk_headers(response: Response) -> None:
    """Add Checkmk headers to the response.

    Adds the Checkmk version and edition to the response headers.
    """
    response.headers[HEADER_CHECKMK_VERSION["name"]] = cmk_version.__version__
    response.headers[HEADER_CHECKMK_EDITION["name"]] = cmk_version.edition(paths.omd_root).short


class VersionedEndpointAdapter(AbstractWSGIApp):
    """Wrap an EndpointDefinition

    Makes a "real" WSGI application out of a versioned definition.
    """

    __slots__ = ("endpoint", "requested_version")

    def __init__(
        self, endpoint: EndpointDefinition, requested_version: APIVersion, debug: bool = False
    ) -> None:
        super().__init__(debug)
        self.endpoint = endpoint
        self.requested_version = requested_version

    @override
    def __repr__(self) -> str:
        return f"<VersionedEndpointAdapter {self.endpoint.metadata.method} {self.endpoint.metadata.path}>"

    @staticmethod
    def _query_args() -> dict[str, list[str]]:
        query_args = request.args
        return {key: query_args.getlist(key) for key in query_args}

    @override
    def wsgi_app(self, environ: WSGIEnvironment, start_response: StartResponse) -> WSGIResponse:
        return self._handle_request(environ, start_response, None)

    def _handle_request(
        self, environ: WSGIEnvironment, start_response: StartResponse, token: AuthToken | None
    ) -> WSGIResponse:
        path_args = environ[ARGS_KEY]
        request_data: RawRequestData = {
            "body": request.data,
            "path": path_args,
            "query": self._query_args(),
            "headers": request.headers,
        }
        api_context = ApiContext.new(
            config=active_config,
            version=self.requested_version,
            etag_if_match=request.if_match,
            host_url=request.host_url,
            user=session.session.user,
            token=token,
        )

        # Can we set this in the request? -> Follow up
        is_testing = str(request.environ.get("paste.testing", "False")).lower() == "true"

        # Create the response
        permission_validator = PermissionValidator.create(
            required_permissions=self.endpoint.permissions.required,
            endpoint_repr=self.endpoint.ident,
            is_testing=is_testing,
        )
        response = handle_endpoint_request(
            endpoint=self.endpoint.request_endpoint(),
            request_data=request_data,
            api_context=api_context,
            permission_validator=permission_validator,
            update_config_generation=update_config_generation,
            do_git_commit=do_git_commit,
            wato_enabled=active_config.wato_enabled,
            wato_use_git=active_config.wato_use_git,
            is_testing=is_testing,
        )
        _add_checkmk_headers(response)

        # Serve the response
        return response(environ, start_response)

    def handle_token_request(
        self, token: AuthToken, environ: WSGIEnvironment, start_response: StartResponse
    ) -> WSGIResponse:
        """Handle a request authenticated with a token.

        This class inherits from AbstractWSGIApp. The wsgi_app therefore has no token attribute.
        Looking at the other instances this wouldn't make sense either. I think this class is not
        really a WSGI App... Having a dedicated methid for token auth is probably not too bad
        anyways."""
        assert token.details.type_ in self.endpoint.allowed_tokens
        return self._handle_request(environ, start_response, token)


class LegacyEndpointAdapter(AbstractWSGIApp):
    """Wrap an Endpoint

    Makes a "real" WSGI application out of an endpoint. Should be refactored away.
    """

    __slots__ = ("endpoint",)

    def __init__(self, endpoint: Endpoint, debug: bool = False) -> None:
        super().__init__(debug)
        self.endpoint = endpoint

    @override
    def __repr__(self) -> str:
        return f"<LegacyEndpointAdapter {self.endpoint!r}>"

    @override
    def wsgi_app(self, environ: WSGIEnvironment, start_response: StartResponse) -> WSGIResponse:
        path_args = environ[ARGS_KEY]

        # Create the response
        wsgi_app: Response = self.endpoint.wrapped(ParameterDict(path_args))

        _add_checkmk_headers(wsgi_app)

        # Serve the response
        return wsgi_app(environ, start_response)


def get_url(environ: WSGIEnvironment) -> str:
    """Reconstruct a URL from a WSGI environment

    >>> get_url({
    ...     'HTTP_HOST': 'localhorst',
    ...     'SERVER_PORT': '81',
    ...     'SERVER_NAME': 'localhost',
    ...     'wsgi.url_scheme': 'http',
    ... })
    '//localhorst'

    >>> get_url({
    ...     'SERVER_PORT': '443',
    ...     'SERVER_NAME': 'localhost',
    ...     'wsgi.url_scheme': 'https',
    ...     'PATH_INFO': '/NO_SITE/check_mk/view.py'
    ... })
    '//localhost/NO_SITE/check_mk/view.py'

    Args:
        environ:
            A WSGI environment

    Returns:
        A HTTP URL.

    """
    # We construct a protocol relative URL so we don't need to know if we are on HTTP or HTTPs.
    # This is important if we are behind a SSL terminating HTTP application proxy, which doesn't
    # forward the protocol used. This solution is more robust in those circumstances.
    host_name = environ["HTTP_HOST"] if environ.get("HTTP_HOST") else environ["SERVER_NAME"]

    return f"//{host_name}{urllib.parse.quote(environ.get('PATH_INFO', ''))}"


def get_filename_from_url(url: str) -> str:
    """return the filename of a url

    >>> get_filename_from_url("//foo/")
    ''
    >>> get_filename_from_url("//foo/bar/")
    ''
    >>> get_filename_from_url("//foo/bar?foo=bar")
    'bar'
    >>> get_filename_from_url("//foo/../foo/bar?foo=bar")
    'bar'
    """
    if url.endswith("/"):
        return ""
    return Path(urllib.parse.urlparse(url).path).name


def _serve_spec(
    target: EndpointTarget,
    url: str,
    extension: Literal["yaml", "json"],
    version: APIVersion,
) -> Response:
    match extension:
        case "yaml":
            content_type = "application/x-yaml; charset=utf-8"
        case "json":
            content_type = "application/json"

    response = Response(status=HTTPStatus.OK)
    response.data = _serialize_spec_cached(target, url, extension, version)
    response.content_type = content_type  # type: ignore[possibly-undefined]
    response.freeze()
    return response


def _serialize_spec_cached(
    target: EndpointTarget,
    url: str,
    extension: Literal["yaml", "json"],
    version: APIVersion,
) -> str:
    spec_mtime = spec_path(target, version).stat().st_mtime
    url_hash = sha256(url.encode("utf-8")).hexdigest()
    cache_file = (
        paths.tmp_dir
        / "rest_api"
        / "spec_cache"
        / f"{version.value}-{target}-{extension}-{url_hash}.spec"
    )
    cache_file.parent.mkdir(parents=True, exist_ok=True)

    try:
        if cache_file.stat().st_mtime > spec_mtime:
            return cache_file.read_text()
    except FileNotFoundError:
        pass

    serialized = _serialize_spec(target, url, extension, version)
    fileio.RealIo(cache_file).write(serialized.encode("utf-8"))
    return serialized


def _serialize_spec(
    target: EndpointTarget,
    url: str,
    extension: Literal["yaml", "json"],
    version: APIVersion,
) -> str:
    serialize: Callable[[dict[str, Any]], str]
    match extension:
        case "yaml":
            serialize = dict_to_yaml
        case "json":
            serialize = json.dumps
    return serialize(_add_site_server(_read_spec(target, version), omd_site(), url))


def _read_spec(target: EndpointTarget, version: APIVersion) -> dict[str, Any]:
    path = spec_path(target, version)
    spec = store.load_object_from_file(path, default={}, debug=False)
    if not spec:
        raise ValueError(f"Failed to load spec from {path}")
    return spec


def _add_site_server(spec: dict[str, Any], site: SiteId, url: str) -> dict[str, Any]:
    """Add the server URL to the spec

    This step needs to happen with the current request context at hand to
    be able to add the protocol and URL currently being used by the client
    """
    spec.setdefault("servers", [])
    add_once(
        spec["servers"],
        {
            "url": url,
            "description": f"Site: {site}",
        },
    )
    return spec


def add_once(coll: list[dict[str, Any]], to_add: dict[str, Any]) -> None:
    """Add an entry to a collection, only once.

    Examples:

        >>> l = []
        >>> add_once(l, {'foo': []})
        >>> l
        [{'foo': []}]

        >>> add_once(l, {'foo': []})
        >>> l
        [{'foo': []}]

    Args:
        coll:
        to_add:

    Returns:

    """
    if to_add in coll:
        return

    coll.append(to_add)
    return


class ServeSpec(AbstractWSGIApp):
    __slots__ = ("target", "extension", "version")

    def __init__(
        self,
        target: EndpointTarget,
        extension: Literal["yaml", "json"],
        version: APIVersion,
        debug: bool = False,
    ) -> None:
        super().__init__(debug)
        self.target = target
        self.extension = extension
        self.version = version

    @override
    def wsgi_app(self, environ: WSGIEnvironment, start_response: StartResponse) -> WSGIResponse:
        def _url(_environ: WSGIEnvironment) -> str:
            return "/".join(get_url(_environ).split("/")[:-1])

        return _serve_spec(
            target=self.target,
            url=_url(environ),
            extension=self.extension,
            version=self.version,
        )(environ, start_response)


class ServeSwaggerUI(AbstractWSGIApp):
    __slots__ = ("prefix", "data")

    def __init__(self, prefix: str = "", debug: bool = False) -> None:
        super().__init__(debug)
        self.prefix = prefix
        self.data: dict[str, Any] | None = None

    @override
    def wsgi_app(self, environ: WSGIEnvironment, start_response: StartResponse) -> WSGIResponse:
        filename = get_filename_from_url(get_url(environ)) or "index.html"

        return send_from_directory(paths.web_dir / "htdocs/openapi/swagger-ui", filename)(
            environ, start_response
        )


def _ensure_authenticated() -> None:
    session.session.persistent = False
    if isinstance(session.session.user, LoggedInNobody):
        # As a user we want the most specific error messages. Due to the errors being
        # generated at the start of the request, where it isn't clear if Checkmk or RESTAPI
        # will take the request, we need to store them and emit them to the user afterwards.
        if session.session.exc:
            raise session.session.exc
        raise MKAuthException("You need to be logged in to access this resource.")
    if isinstance(session.session.user, LoggedInSuperUser | LoggedInRemoteSite):
        # A pseudo user has no session state to check: no second factor, no password.
        return

    # Not defined in the case as this allows us to understand if a user go direct to 'logged_in'
    if session.session.session_info.session_state == "credentials_needed":
        session.session.check_and_update_session_state()

    match session.session.session_info.session_state:
        case "second_factor_auth_needed":
            raise MKAuthException("Two-factor authentication is required.")
        case "second_factor_setup_needed":
            raise MKAuthException("Two-factor setup is required for user.")
        case "password_change_needed":
            raise MKAuthException("Password change is required.")
        case _:
            return


def _has_dot_segments(environ: WSGIEnvironment) -> bool:
    """Tell if the raw request path contains a "." or ".." segment, also when url-encoded.

    Apache decodes "%2e" and resolves dot segments before handing the request over, so
    PATH_INFO can't tell "1.0/version/%2e%2e/foo" from "1.0/foo". REQUEST_URI is the path
    as the client sent it to the site Apache.

    Behind the system Apache this never fires: its proxy forwards the already normalized
    path, so the system Apache rejects such requests itself (see omdlib.system_apache).
    This check covers requests that reach the site Apache directly.

    >>> _has_dot_segments({"REQUEST_URI": "/site/check_mk/api/1.0/version/%2E%2e/foo"})
    True
    >>> _has_dot_segments({"REQUEST_URI": "/site/check_mk/api/1.0/./version"})
    True
    >>> _has_dot_segments({"REQUEST_URI": "/site/check_mk/api/1.0/objects/host/my..host"})
    False
    >>> _has_dot_segments({"REQUEST_URI": "/site/check_mk/api/1.0/version?q=../.."})
    False
    >>> _has_dot_segments({})
    False
    """
    raw_path = environ.get("REQUEST_URI", "").partition("?")[0]
    return any(segment in (".", "..") for segment in urllib.parse.unquote(raw_path).split("/"))


type AdaptedEndpointMapByVersion = dict[APIVersion, dict[EndpointIdent, AbstractWSGIApp]]

type RulesByVersion = dict[APIVersion, list[Rule]]

type MapByVersion = dict[APIVersion, Map]


def _get_cmk_token(environ: WSGIEnvironment, token_failure_detail: str | None) -> AuthToken | None:
    if not (
        (auth_header := environ.get("HTTP_AUTHORIZATION", ""))
        and auth_header.startswith("CMK-TOKEN ")
    ):
        return None
    try:
        return parse_token_and_validate(
            auth_header.removeprefix("CMK-TOKEN ").strip(),
            request.remote_addr,
            datetime.now(tz=UTC),
        )
    except (MKUnknownTokenException, MKTokenExpiredOrRevokedException) as exc:
        if token_failure_detail is None:
            raise
        raise MKUnauthenticatedException(token_failure_detail) from exc


class CheckmkRESTAPI(AbstractWSGIApp):
    __slots__ = (
        "_url_map_lock",
        "_versioned_url_map",
        "_versioned_endpoints",
        "_versioned_rules",
        "testing",
    )

    def __init__(self, debug: bool = False, testing: bool = False) -> None:
        super().__init__(debug)
        # This intermediate data structure is necessary because `Rule`s can't contain anything
        # other than str anymore. Technically they could, but the typing is now fixed to str.

        self._versioned_url_map: MapByVersion = {}
        self._versioned_endpoints: AdaptedEndpointMapByVersion = {}
        self._versioned_rules: RulesByVersion = {}
        # The map of a version is built by the first request to it. Concurrent requests run in
        # threads, and building the map resets the data of the version first.
        self._url_map_lock = threading.Lock()

        self.testing = testing

        # with tracer.span("Build versioned URL map on CheckmkRESTAPI init"):
        #     self._url_map = self._build_versioned_url_map()

    def _build_versioned_url_map(self, version: APIVersion) -> Map:
        self._versioned_endpoints[version] = {}
        self._versioned_rules[version] = []

        with tracer.span(f"Building versioned rules for version {version}"):
            with tracer.span("Discovering endpoints"):
                endpoints = discover_endpoints(version)

            with tracer.span("Building routes"):
                for endpoint in endpoints.values():
                    if isinstance(endpoint, Endpoint):
                        legacy_endpoint = LegacyEndpointAdapter(endpoint)
                        self._add_versioned_rule(
                            path_entries=[legacy_endpoint.endpoint.default_path],
                            endpoint=legacy_endpoint,
                            method=legacy_endpoint.endpoint.method,
                            content_type=legacy_endpoint.endpoint.content_type,
                            version=version,
                        )

                    else:
                        versioned_endpoint = VersionedEndpointAdapter(
                            endpoint, requested_version=version
                        )
                        self._add_versioned_rule(
                            path_entries=[
                                format_to_routing_path(versioned_endpoint.endpoint.metadata.path)
                            ],
                            endpoint=versioned_endpoint,
                            method=versioned_endpoint.endpoint.metadata.method,
                            content_type=versioned_endpoint.endpoint.metadata.content_type,
                            version=version,
                        )

            with tracer.span("Adding documentation rules"):
                # TODO: These rules are from legacy. Need update to versioned
                self._add_versioned_rule(
                    path_entries=["/openapi-swagger-ui.yaml"],
                    endpoint=ServeSpec("swagger-ui", "yaml", version=version),
                    content_type="application/yaml",
                    version=version,
                )
                self._add_versioned_rule(
                    path_entries=["/openapi-swagger-ui.json"],
                    endpoint=ServeSpec("swagger-ui", "json", version=version),
                    content_type="application/json",
                    version=version,
                )
                self._add_versioned_rule(
                    path_entries=["/openapi-doc.yaml"],
                    endpoint=ServeSpec("doc", "yaml", version=version),
                    content_type="application/yaml",
                    version=version,
                )
                self._add_versioned_rule(
                    path_entries=["/openapi-doc.json"],
                    endpoint=ServeSpec("doc", "json", version=version),
                    content_type="application/json",
                    version=version,
                )
                self._add_versioned_rule(
                    path_entries=["/ui/openapi-swagger-ui.yaml"],
                    endpoint=ServeSpec("swagger-ui", "yaml", version=version),
                    content_type="application/yaml",
                    version=version,
                )
                self._add_versioned_rule(
                    path_entries=["/ui/", "/ui/<path:path>"],
                    endpoint=ServeSwaggerUI(prefix="/[^/]+/check_mk/api/[^/]+/ui"),
                    content_type="text/html",
                    version=version,
                )
        with tracer.span("Mounting rules"):
            return Map([Submount("/<_site>/check_mk/api/", self._versioned_rules[version])])

    def _add_versioned_rule(
        self,
        path_entries: list[str],
        endpoint: AbstractWSGIApp,
        version: APIVersion,
        content_type: str | None,
        method: HTTPMethod | None = None,
    ) -> None:
        if method is None:
            method = "get"

        for path in path_entries:
            path = path.lstrip("/")
            key = f"{version.value}:{method}:{path}:{content_type}"

            self._versioned_rules[version].append(
                Rule(f"/{version.value}/{path}", methods=[method], endpoint=key)
            )
            self._versioned_endpoints[version][key] = endpoint

            if version == APIVersion.V1:
                # alias 1.0 to v1
                key = f"1.0:{method}:{path}:{content_type}"
                self._versioned_rules[version].append(
                    Rule(f"/1.0/{path}", methods=[method], endpoint=key)
                )
                self._versioned_endpoints[version][key] = endpoint

    @tracer.instrument("CheckmkRESTAPI._lookup_destination")
    def _lookup_destination(  # type: ignore[misc]
        self, environ: WSGIEnvironment
    ) -> tuple[AbstractWSGIApp, PathArgs, APIVersion]:
        """Match the URL which is requested with the corresponding endpoint.

        The returning of the path variables should be considered a hack and should be removed
        once the call graph to the Endpoint class is properly refactored.
        """
        if _has_dot_segments(environ):
            raise BadRequest("The request path must not contain '.' or '..' segments.")

        # example: /heute/check_mk/api/v1/openapi-doc.yaml
        requested_version_str = environ.get("PATH_INFO", "").split("/")[4]

        try:
            # "1.0" is kept as a legacy alias for APIVersion.V1 (backwards compatibility)
            requested_version = (
                APIVersion.V1
                if requested_version_str == "1.0"
                else APIVersion.from_string(requested_version_str)
            )

        except ValueError:
            raise NotFound

        if self._versioned_url_map.get(requested_version) is None:
            with self._url_map_lock:
                if self._versioned_url_map.get(requested_version) is None:
                    with tracer.span(f"Building url map for version {requested_version}"):
                        self._versioned_url_map[requested_version] = self._build_versioned_url_map(
                            requested_version
                        )

        with tracer.span("Bind to environment and parse URL"):
            urls = self._versioned_url_map[requested_version].bind_to_environ(environ)

            result: tuple[str, PathArgs] = urls.match(return_rule=False)
            endpoint_ident, matched_path_args = result

            # Remove _site (see Submount above), so the validators don't go crazy.
            path_args = {key: value for key, value in matched_path_args.items() if key != "_site"}

        return (
            self._versioned_endpoints[requested_version][endpoint_ident],
            path_args,
            requested_version,
        )

    @override
    def wsgi_app(self, environ: WSGIEnvironment, start_response: StartResponse) -> WSGIResponse:
        response: WSGIApplication

        try:
            wsgi_endpoint, path_args, _requested_version = self._lookup_destination(environ)

            if isinstance(wsgi_endpoint, LegacyEndpointAdapter):
                g.endpoint = wsgi_endpoint.endpoint

            # This is an implicit dependency, as we only know the args at runtime, but the
            # function at setup-time.
            environ[ARGS_KEY] = path_args

            token_failure_detail = (
                wsgi_endpoint.endpoint.token_failure_detail
                if isinstance(wsgi_endpoint, VersionedEndpointAdapter)
                else None
            )
            if (
                (token := _get_cmk_token(environ, token_failure_detail))
                and isinstance(wsgi_endpoint, VersionedEndpointAdapter)
                and token.details.type_ in wsgi_endpoint.endpoint.allowed_tokens
            ):
                return wsgi_endpoint.handle_token_request(token, environ, start_response)

            # Only the GUI will persist sessions. You can log into the REST API using GUI
            # credentials, but accessing the REST API will never touch the session store. We also
            # don't want to have cookies sent to the HTTP client whenever one is logged in using
            # the header methods.
            _ensure_authenticated()

            # A Checmk Reserved endpoint can only be accessed with the site secret. The caller is
            # authenticated at this point and merely lacks the rights for this endpoint, so this
            # is forbidden (403), not unauthorized (401).
            if (
                isinstance(wsgi_endpoint, LegacyEndpointAdapter)
                and wsgi_endpoint.endpoint.internal_user_only
                and not isinstance(session.session.user, LoggedInSuperUser)
            ):
                raise RestAPIForbiddenException(
                    title=HTTPStatus.FORBIDDEN.phrase,
                    detail="This endpoint is reserved for Checkmk.",
                )

            # A remote site reaches the endpoints that declare themselves for it, and no others.
            # Denying by default matters: the distributed setup secret authenticates against every
            # site, so without this an endpoint that requires no permission would accept it.
            remote_site_only = (
                isinstance(wsgi_endpoint, VersionedEndpointAdapter)
                and wsgi_endpoint.endpoint.remote_site_only
            )
            caller_is_remote_site = isinstance(session.session.user, LoggedInRemoteSite)
            if remote_site_only and not caller_is_remote_site:
                raise RestAPIForbiddenException(
                    title=HTTPStatus.FORBIDDEN.phrase,
                    detail="This endpoint is reserved for remote sites.",
                )
            if caller_is_remote_site and not remote_site_only:
                raise RestAPIForbiddenException(
                    title=HTTPStatus.FORBIDDEN.phrase,
                    detail="This endpoint is not available to a remote site.",
                )

            return wsgi_endpoint(environ, start_response)

        except ProblemException as exc:
            response = exc.to_problem()

        except MKHTTPException as exc:
            assert isinstance(exc.status, int)
            response = problem(
                status=exc.status,
                title=http.client.responses[exc.status],
                detail=str(exc),
            )

        except RestAPIRequestGeneralException as exc:
            response = exc.to_problem()

        except RestAPIPermissionException as exc:
            response = crash_report_response(exc)

        except RestAPIResponseGeneralException as exc:
            response = crash_report_response(exc)

        except HTTPException as exc:
            assert isinstance(exc.code, int)
            response = problem(
                status=exc.code,
                title=http.client.responses[exc.code],
                detail=str(exc),
            )

        # I added MKGeneralException during a refactoring, but I did not check if it is needed.
        except (MKException, MKCryptoException, MKGeneralException) as exc:
            if self.debug and not self.testing:
                raise
            response = problem(
                status=EXCEPTION_STATUS.get(type(exc), HTTPStatus.INTERNAL_SERVER_ERROR),
                title="An exception occurred.",
                detail=str(exc),
            )

        except LivestatusTestingError as exc:
            if self.testing:
                raise  # this makes it easier to read incorrect expected queries in tests
            response = crash_report_response(exc)

        except Exception as exc:
            if self.debug and not self.testing:
                raise
            response = crash_report_response(exc)

        return response(environ, start_response)


class RestAPIException(TypedDict):
    description: str
    detail: str
    ext: dict[str, Any] | None
    fields: dict[str, Any] | None


class RequestInfo(TypedDict):
    data_received: Any
    method: str
    headers: dict[str, Any]


class RestAPIDetails(TypedDict):
    crash_report_url: dict[str, Any]
    rest_api_exception: NotRequired[RestAPIException]
    request_info: RequestInfo
    check_mk_info: dict[str, Any]


class APICrashReport(ABCCrashReport[RestAPIDetails]):
    """API specific crash reporting class."""

    @classmethod
    @override
    def type(cls) -> str:
        return "rest_api"
