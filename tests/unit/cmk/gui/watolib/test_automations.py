#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

from http import HTTPStatus

import pytest
from flask import Flask

import cmk.ccc.version as cmk_version
from cmk.ccc.exceptions import MKGeneralException
from cmk.gui.watolib.automations import get_url_raw, verify_request_compatibility
from cmk.utils import paths


class _FakeResponse:
    def __init__(self, headers: dict[str, str]) -> None:
        self.status_code = HTTPStatus.OK
        self.headers = headers
        self.text = "ok"
        self.encoding = ""


def _serve(monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]) -> None:
    def post(*_args: object, **_kwargs: object) -> _FakeResponse:
        return _FakeResponse(headers)

    monkeypatch.setattr("requests.post", post)


def test_remote_not_allowed_by_licensing_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(
        monkeypatch,
        {"x-checkmk-version": cmk_version.__version__, "x-checkmk-edition": "cloud"},
    )

    with pytest.raises(MKGeneralException, match="Checkmk Cloud is not allowed"):
        get_url_raw("https://remote/automation.py", insecure=False)


@pytest.mark.parametrize(
    "remote_version",
    [
        pytest.param("2.4.0p30", id="older major"),
        pytest.param("2.4.0-2026.11.26", id="older major daily"),
    ],
)
def test_remote_on_older_major_is_refused(
    monkeypatch: pytest.MonkeyPatch, remote_version: str
) -> None:
    _serve(monkeypatch, {"x-checkmk-version": remote_version, "x-checkmk-edition": "pro"})

    with pytest.raises(MKGeneralException, match="Target version too old"):
        get_url_raw("https://remote/automation.py", insecure=False)


@pytest.mark.parametrize(
    "remote_version",
    [
        pytest.param(cmk_version.__version__, id="same version"),
        pytest.param("3.0.0", id="3.0.0"),
        pytest.param("3.0.0-beta.1", id="3.0.0-beta.1"),
        pytest.param("3.0.1-rc.2", id="3.0.1-rc.2"),
        pytest.param("3.0.2-daily.20261126", id="3.0.2-daily"),
        pytest.param("3.1.0", id="3.1.0"),
        pytest.param("4.0.0", id="4.0.0"),
        pytest.param("2021.12.13", id="old style nightly"),
        pytest.param("not-a-version", id="unparsable"),
    ],
)
def test_remote_not_older_than_central_is_accepted(
    monkeypatch: pytest.MonkeyPatch, remote_version: str
) -> None:
    _serve(
        monkeypatch,
        {
            "x-checkmk-version": remote_version,
            "x-checkmk-edition": cmk_version.edition(paths.omd_root).short,
        },
    )

    response = get_url_raw("https://remote/automation.py", insecure=False)

    assert response.text == "ok"


def test_remote_without_version_headers_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, {})

    response = get_url_raw("https://remote/automation.py", insecure=False)

    assert response.text == "ok"


@pytest.mark.parametrize(
    "central_version",
    [
        pytest.param("3.0.0", id="3.0.0"),
        pytest.param("3.0.0-beta.1", id="3.0.0-beta.1"),
        pytest.param("3.0.1-rc.2", id="3.0.1-rc.2"),
        pytest.param("3.0.2-daily.20261126", id="3.0.2-daily"),
        pytest.param("3.1.0", id="3.1.0"),
    ],
)
def test_request_from_newer_central_site_is_refused(flask_app: Flask, central_version: str) -> None:
    with flask_app.test_request_context(
        headers={
            "x-checkmk-version": central_version,
            "x-checkmk-edition": cmk_version.edition(paths.omd_root).short,
        }
    ):
        with pytest.raises(MKGeneralException, match="are not compatible"):
            verify_request_compatibility(ignore_license_compatibility=True)
