#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import base64
from dataclasses import replace
from http import HTTPStatus

import httpx
import pytest

from scripts.gerrit_api.client import GerritClient
from scripts.gerrit_api.werks import (
    werk_version_on_branch,
    WerkDetails,
    WerkImpact,
    WerksParser,
)

_WERK_V3 = """[//]: # (werk v3)
# Setup: unauthorized host diagnostics

key        | value
---------- | ---
date       | 2026-11-25T15:30:58.013070+00:00
class      | security
edition    | community
component  | wato
level      | 1
compatible | yes
"""


def test_werk_v3_without_version_is_parsed_with_no_version() -> None:
    parser = WerksParser(file_path=".werks/18504.md", raw_werk=_WERK_V3)

    details = parser.details

    assert (details.ID, details.SUMMARY, details.VERSION, details.IMPACT) == (
        18504,
        "Setup: unauthorized host diagnostics",
        None,
        WerkImpact.LOW,
    )


def test_werk_with_version_keeps_it() -> None:
    raw = _WERK_V3.replace("level      | 1", "level      | 1\nversion    | 2.5.0p23")
    parser = WerksParser(file_path=".werks/18504.md", raw_werk=raw)

    details = parser.details

    assert details.VERSION == "2.5.0p23"


def test_werk_without_level_is_rejected() -> None:
    raw = _WERK_V3.replace("level      | 1\n", "")
    parser = WerksParser(file_path=".werks/18504.md", raw_werk=raw)

    with pytest.raises(ValueError, match=r"missing required fields: \['level'\]"):
        _ = parser.details


def test_werk_summary_is_the_title_not_a_section_heading() -> None:
    raw = _WERK_V3 + "\nDescription.\n\n### Vulnerability Management\n\nWe have rated the issue.\n"
    parser = WerksParser(file_path=".werks/18504.md", raw_werk=raw)

    details = parser.details

    assert details.SUMMARY == "Setup: unauthorized host diagnostics"


def _gerrit_with_branch_files(files: dict[str, str]) -> GerritClient:
    def gerrit(request: httpx.Request) -> httpx.Response:
        for path, content in files.items():
            if request.url.raw_path.decode().endswith(
                f"/branches/2.5.0/files/{path.replace('/', '%2F')}/content"
            ):
                return httpx.Response(
                    HTTPStatus.OK, text=base64.b64encode(content.encode()).decode()
                )
        return httpx.Response(HTTPStatus.NOT_FOUND)

    return GerritClient("user", "creds", transport=httpx.MockTransport(gerrit))


_MERGED_WITHOUT_VERSION = WerkDetails(
    ID=18504, SUMMARY="Setup: unauthorized host diagnostics", VERSION=None, FILE=".werks/18504.md"
)


@pytest.mark.parametrize(
    "werk",
    [
        pytest.param(_MERGED_WITHOUT_VERSION, id="merged-without-version"),
        pytest.param(replace(_MERGED_WITHOUT_VERSION, VERSION="2.5.0p21"), id="version-changed"),
    ],
)
def test_werk_version_on_branch_is_the_one_set_later(werk: WerkDetails) -> None:
    released = _WERK_V3.replace("level      | 1", "level      | 1\nversion    | 2.5.0p22")
    client = _gerrit_with_branch_files({".werks/18504.md": released})

    version = werk_version_on_branch(client, "2.5.0", werk)

    assert version == "2.5.0p22"


def test_werk_version_on_branch_is_none_while_without_version() -> None:
    client = _gerrit_with_branch_files({".werks/18504.md": _WERK_V3})

    version = werk_version_on_branch(client, "2.5.0", _MERGED_WITHOUT_VERSION)

    assert version is None


def test_werk_deleted_on_branch_is_reported() -> None:
    client = _gerrit_with_branch_files({})

    with pytest.raises(FileNotFoundError):
        werk_version_on_branch(client, "2.5.0", _MERGED_WITHOUT_VERSION)


def test_werk_unparseable_on_branch_is_reported() -> None:
    broken = _WERK_V3.replace("level      | 1\n", "")
    client = _gerrit_with_branch_files({".werks/18504.md": broken})

    with pytest.raises(ValueError, match="missing required fields"):
        werk_version_on_branch(client, "2.5.0", _MERGED_WITHOUT_VERSION)
