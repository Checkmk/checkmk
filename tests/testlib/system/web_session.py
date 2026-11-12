#!/usr/bin/env python3
# Copyright (C) 2019 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""This module provides a class for managing web sessions with a Checkmk site.

It contains methods for handling HTTP requests, verifying HTML page resources, and
managing authentication.

Note: this implementation is purely request-based and does not manage cookies or running
JavaScript scripts.
"""

import logging
import os
import re
import urllib.parse
from collections.abc import Collection, Container
from http import HTTPStatus
from http.cookiejar import Cookie

import requests
from bs4 import BeautifulSoup

from tests.testlib.common.version import edition_from_env


class APIError(Exception):
    pass


logger = logging.getLogger()

LOGIN_PAGE_MARKER = "<cmk-login-page"
LEGACY_LOGIN_PAGE_PATTERNS = ("_username", "_password", "_login")


class CMKWebSession:
    def __init__(self, site) -> None:  # type: ignore[no-untyped-def]
        super().__init__()
        # Resources are only fetched and verified once per session
        self.verified_resources: set[str] = set()
        self.site = site
        self.session = requests.Session()

    def check_redirect(self, path: str, expected_target: str | None = None) -> None:
        response = self.get(path, expected_code=HTTPStatus.FOUND, allow_redirects=False)
        if expected_target and response.headers["Location"] != expected_target:
            raise AssertionError(
                "REDIRECT FAILED: '{}' != '{}'".format(
                    response.headers["Location"], expected_target
                )
            )

    def get(self, *args, **kwargs) -> requests.Response:  # type: ignore[no-untyped-def]
        return self.request("get", *args, **kwargs)

    def post(self, *args, **kwargs) -> requests.Response:  # type: ignore[no-untyped-def]
        return self.request("post", *args, **kwargs)

    def request(  # type: ignore[no-untyped-def]
        self,
        method: str,
        path: str,
        expected_code: int = HTTPStatus.OK,
        *,
        allow_redirect_to_login: bool = False,
        **kwargs,
    ) -> requests.Response:
        url = self.site.url_for_path(path)

        # May raise "requests.exceptions.ConnectionError: ('Connection aborted.', BadStatusLine("''",))"
        # suddenly without known reason. This may be related to some
        # apache or HTTP/1.1 issue when working with keepalive connections. See
        #   https://www.google.de/search?q=connection+aborted+Connection+aborted+bad+status+line
        #   https://github.com/mikem23/keepalive-race
        # Trying to workaround this by trying the problematic request a second time.
        try:
            response = self.session.request(method, url, **kwargs)
        except requests.exceptions.ConnectionError as e:
            if "Connection aborted" in "%s" % e:
                response = self.session.request(method, url, **kwargs)
            else:
                raise

        self._handle_http_response(response, expected_code, allow_redirect_to_login)
        return response

    def _handle_http_response(
        self, response: requests.Response, expected_code: int, allow_redirect_to_login: bool
    ) -> None:
        if response.status_code != expected_code:
            raise AssertionError(
                "Got invalid status code (%d != %d) for URL %s (Location: %s)"
                % (
                    response.status_code,
                    expected_code,
                    response.url,
                    response.headers.get("Location", "None"),
                )
            )

        if not allow_redirect_to_login and response.history and "check_mk/login.py" in response.url:
            raise AssertionError(
                "Followed redirect (%d) %s -> %s"
                % (response.history[0].status_code, response.history[0].url, response.url)
            )

        if self._get_mime_type(response) == "text/html":
            soup = BeautifulSoup(response.text, "lxml")

            self._find_errors(response.text)
            self._check_html_page_resources(response.url, soup)

    def _get_mime_type(self, response: requests.Response) -> str:
        if "Content-Type" not in response.headers:
            raise RuntimeError(f"Response for {response.url} has no Content-Type header")
        return response.headers["Content-Type"].split(";", 1)[0]

    def _find_errors(self, body: str) -> None:
        matches = re.search("<div class=error>(.*?)</div>", body, re.M | re.DOTALL)
        if matches:
            raise AssertionError("Found error message: %s" % matches.groups())

    def _check_html_page_resources(self, url: str | bytes | None, soup: BeautifulSoup) -> None:
        base_url = urllib.parse.urlparse(url).path
        if ".py" in base_url:
            base_url = os.path.dirname(base_url)

        # There might be other resources like iframe, audio, ... but we don't care about them
        self._check_resources(soup, base_url, "img", "src", ["image/png", "image/svg+xml"])
        self._check_resources(
            soup,
            base_url,
            "script",
            "src",
            ["application/javascript", "text/javascript"],
            filters=None,
        )
        self._check_resources(
            soup, base_url, "link", "href", ["text/css"], filters=[("rel", "stylesheet")]
        )
        self._check_resources(
            soup,
            base_url,
            "link",
            "href",
            ["image/vnd.microsoft.icon"],
            filters=[("rel", "shortcut icon")],
        )

    def _check_resources(
        self,
        soup: BeautifulSoup,
        base_url: str | bytes,
        tag: str,
        attr: str,
        allowed_mime_types: Container[str],
        filters: Collection[tuple[str, str]] | None = None,
    ) -> None:
        for url in self._find_resource_urls(tag, attr, soup, filters):
            # Only check resources once per session
            if url in self.verified_resources:
                continue
            self.verified_resources.add(url)

            if url.startswith("/"):
                raise RuntimeError(f"Expected a relative resource URL, got {url!r}")
            assert isinstance(base_url, str)
            req = self.get(base_url + "/" + url, verify=False)

            mime_type = self._get_mime_type(req)
            if mime_type not in allowed_mime_types:
                raise AssertionError(
                    f"Resource {url!r} has mime type {mime_type!r}, allowed: {allowed_mime_types}"
                )

    def _find_resource_urls(
        self,
        tag: str,
        attribute: str,
        soup: BeautifulSoup,
        filters: Collection[tuple[str, str]] | None = None,
    ) -> list[str]:
        urls: list[str] = []

        # TODO: Typing chaos ahead! Clarify PageElement/Tag/NavigableString
        for element in soup.find_all(tag):
            try:
                skip = False
                for attr, val in filters or []:
                    if element[attr] != val:
                        skip = True
                        break

                if not skip and isinstance(url := element[attribute], str):
                    urls.append(url)
            except KeyError:
                pass

        return urls

    def login(
        self,
        username: str = "cmkadmin",
        password: str = "cmk",
    ) -> None:
        r = self.get("", allow_redirect_to_login=True)

        main_page_patterns = ("sidebar", "dashboard.py")
        logged_in = all(_ in r.text for _ in main_page_patterns) and not self._is_login_page(r.text)

        if logged_in:
            raise RuntimeError("Logged in unexpectedly!")

        if not self._is_login_page(r.text):
            raise AssertionError(f"{LOGIN_PAGE_MARKER} not found in login page - page broken?")

        r = self.post(
            "login.py",
            data={
                "filled_in": "login",
                "_username": username,
                "_password": password,
                "_login": "Login",
            },
        )
        auth_cookie = self.session.cookies.get(f"auth_{self.site.id}")
        if not auth_cookie:
            raise AssertionError("Login did not set an auth cookie")
        if not auth_cookie.startswith(f"{username}:"):
            raise AssertionError(f"Auth cookie is not for {username!r}: {auth_cookie!r}")

        main_page = r.text
        for pattern in main_page_patterns:
            if pattern not in main_page:
                raise AssertionError(f"{pattern} not found in main page - page broken?")

    @staticmethod
    def _is_login_page(text: str) -> bool:
        return LOGIN_PAGE_MARKER in text or all(_ in text for _ in LEGACY_LOGIN_PAGE_PATTERNS)

    def logout(self) -> None:
        r = self.get("logout.py", allow_redirect_to_login=True)
        if not self._is_login_page(r.text):
            raise AssertionError("Logout did not land on the login page")

    def is_logged_in(self) -> bool:
        """Check whether this session has an auth cookie and can access a protected page.

        On cloud, only the cookie is checked because forwarding to change_log.py would
        trigger the OAuth mock and establish a session as a side effect."""
        if self.get_auth_cookie() is None:
            return False
        if edition_from_env().is_cloud_edition():
            return True
        return "Change log (Werks)" in self.get("change_log.py", allow_redirect_to_login=True).text

    def get_auth_cookie(self) -> Cookie | None:
        """return the auth cookie

        apparently the get on these cookies return a str with only some information, also this is
        untyped and mypy would need some suppressions.
        We usually get two cookies so this for loop should not hurt too much"""

        for cookie in self.session.cookies:
            if cookie.name == f"auth_{self.site.id}":
                return cookie
        return None
