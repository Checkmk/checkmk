#!/usr/bin/env python3
# Copyright (C) 2022 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import functools
from http import HTTPStatus
from wsgiref.types import WSGIApplication

from flask import Blueprint, current_app, make_response, Response, send_from_directory

from cmk.ccc import fileio
from cmk.ccc.site import get_omd_config
from cmk.gui import hooks, sites
from cmk.gui.openapi.framework.api_config import APIVersion
from cmk.gui.request_globals import set_global_vars
from cmk.gui.wsgi.applications import CheckmkRESTAPI
from cmk.gui.wsgi.middleware import OverrideRequestMethod
from cmk.utils import paths
from cmk.utils.paths import omd_root

rest_api = Blueprint(
    "rest-api",
    __name__,
    url_prefix="/<string:site>/check_mk/api",
)
# Global variables (through the g object) which we need in every request.
rest_api.before_app_request(set_global_vars)


@functools.lru_cache
def app_instance(debug: bool, testing: bool) -> WSGIApplication:
    app = CheckmkRESTAPI(debug=debug, testing=testing)
    return OverrideRequestMethod(app.wsgi_app)


@rest_api.before_request
def before_request() -> None:
    hooks.call("request-start")


@rest_api.after_request
def after_request(response: Response) -> Response:
    fileio.release_all_locks()
    sites.disconnect()
    hooks.call("request-end")
    return response


@rest_api.route("/<string:version>/<path:path>", methods=["GET", "PUT", "POST", "DELETE", "PATCH"])
def endpoint(site: str, version: str, path: str) -> WSGIApplication:  # noqa: ARG001
    # TODO: Carve out parts from `CheckmkRESTAPI` and move them here, decorated by @rest_api.route
    return app_instance(debug=current_app.debug, testing=current_app.testing)


@rest_api.route("/doc/", defaults={"file_name": "index.html"})
@rest_api.route("/doc/<path:file_name>")
def serve_redoc(site: str, file_name: str) -> Response:  # noqa: ARG001
    return _serve_redoc_file(file_name, spec_url="../1.0/openapi-doc.yaml")


@rest_api.route("/<string:version>/doc/", defaults={"file_name": "index.html"})
@rest_api.route("/<string:version>/doc/<path:file_name>")
def serve_versioned_redoc(site: str, version: str, file_name: str) -> Response:  # noqa: ARG001
    try:
        api_version = APIVersion.V1 if version == "1.0" else APIVersion.from_string(version)
    except ValueError:
        return make_response(HTTPStatus.NOT_FOUND.phrase, HTTPStatus.NOT_FOUND)
    return _serve_redoc_file(file_name, spec_url=f"../../{api_version}/openapi-doc.yaml")


def _serve_redoc_file(file_name: str, spec_url: str) -> Response:
    if file_name == "index.html":
        content = (paths.web_dir / "htdocs/openapi/index.html").read_text()
        return make_response(content.format(spec_url=spec_url))
    return send_from_directory(paths.web_dir / "htdocs/openapi", file_name)


@functools.lru_cache
def _get_receiver_port() -> int:
    # make sure we really only ever report a number and nothing more
    return int(get_omd_config(omd_root)["CONFIG_AGENT_RECEIVER_PORT"])


@rest_api.route("/<string:version>/domain-types/internal/actions/discover-receiver/invoke")
def discover_receiver(site: str, version: str) -> Response:  # noqa: ARG001
    """Report the port of the agent receiver

    We report the agent receivers port on this unprotected URL.
    We don't give away information here that an attacker could not find out with a port scan.
    """
    return make_response(f"{_get_receiver_port()}", HTTPStatus.OK)


__all__ = ["rest_api"]
