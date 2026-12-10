#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

import pytest

from cmk.plugins.aws_v2.special_agent.credentials import redact_credentials, role_session_name

_IMDS_CREDENTIALS = b"""{
  "Code" : "Success",
  "LastUpdated" : "2026-11-13T10:00:00Z",
  "Type" : "AWS-HMAC",
  "AccessKeyId" : "ASIAEXAMPLEKEYID",
  "SecretAccessKey" : "exampleSecretAccessKey",
  "Token" : "exampleSessionToken",
  "Expiration" : "2026-11-13T16:00:00Z"
}"""

_IMDS_CREDENTIALS_REDACTED = b"""{
  "Code" : "Success",
  "LastUpdated" : "2026-11-13T10:00:00Z",
  "Type" : "AWS-HMAC",
  "AccessKeyId" : "****",
  "SecretAccessKey" : "****",
  "Token" : "****",
  "Expiration" : "2026-11-13T16:00:00Z"
}"""

_ASSUME_ROLE_RESPONSE = b"""<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">
  <AssumeRoleResult>
    <AssumedRoleUser>
      <AssumedRoleId>AROAEXAMPLE:checkmk-mysite</AssumedRoleId>
      <Arn>arn:aws:sts::123456789012:assumed-role/checkmk/checkmk-mysite</Arn>
    </AssumedRoleUser>
    <Credentials>
      <AccessKeyId>ASIAEXAMPLEKEYID</AccessKeyId>
      <SecretAccessKey>exampleSecretAccessKey</SecretAccessKey>
      <SessionToken>exampleSessionToken</SessionToken>
      <Expiration>2026-11-13T11:00:00Z</Expiration>
    </Credentials>
  </AssumeRoleResult>
</AssumeRoleResponse>"""

_ASSUME_ROLE_RESPONSE_REDACTED = b"""<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">
  <AssumeRoleResult>
    <AssumedRoleUser>
      <AssumedRoleId>AROAEXAMPLE:checkmk-mysite</AssumedRoleId>
      <Arn>arn:aws:sts::123456789012:assumed-role/checkmk/checkmk-mysite</Arn>
    </AssumedRoleUser>
    <Credentials>
      <AccessKeyId>****</AccessKeyId>
      <SecretAccessKey>****</SecretAccessKey>
      <SessionToken>****</SessionToken>
      <Expiration>2026-11-13T11:00:00Z</Expiration>
    </Credentials>
  </AssumeRoleResult>
</AssumeRoleResponse>"""

_SSO_ROLE_CREDENTIALS = (
    b'{"roleCredentials": {"accessKeyId": "ASIAEXAMPLEKEYID",'
    b' "secretAccessKey": "exampleSecretAccessKey", "sessionToken": "exampleSessionToken",'
    b' "expiration": 1795000000000}}'
)

_SSO_ROLE_CREDENTIALS_REDACTED = (
    b'{"roleCredentials": {"accessKeyId": "****",'
    b' "secretAccessKey": "****", "sessionToken": "****",'
    b' "expiration": 1795000000000}}'
)

_SSO_OIDC_CREATE_TOKEN = (
    b'{"accessToken": "exampleAccessToken", "expiresIn": 28800, "idToken": "exampleIdToken",'
    b' "refreshToken": "exampleRefreshToken", "tokenType": "Bearer"}'
)

_SSO_OIDC_CREATE_TOKEN_REDACTED = (
    b'{"accessToken": "****", "expiresIn": 28800, "idToken": "****",'
    b' "refreshToken": "****", "tokenType": "Bearer"}'
)

_DESCRIBE_INSTANCES = b"<DescribeInstancesResponse><reservationSet/></DescribeInstancesResponse>"


@pytest.mark.parametrize(
    "site, expected",
    [
        pytest.param("mysite", "checkmk-mysite", id="site"),
        pytest.param(None, "checkmk", id="no site"),
        pytest.param("", "checkmk", id="empty site"),
    ],
)
def test_role_session_name_names_the_site(site: str | None, expected: str) -> None:
    assert role_session_name(site) == expected


@pytest.mark.parametrize(
    "body, expected",
    [
        pytest.param(
            _IMDS_CREDENTIALS,
            _IMDS_CREDENTIALS_REDACTED,
            id="instance metadata JSON -> credential values masked",
        ),
        pytest.param(
            _ASSUME_ROLE_RESPONSE,
            _ASSUME_ROLE_RESPONSE_REDACTED,
            id="STS AssumeRole XML -> credential values masked",
        ),
        pytest.param(
            _SSO_ROLE_CREDENTIALS,
            _SSO_ROLE_CREDENTIALS_REDACTED,
            id="SSO GetRoleCredentials JSON -> credential values masked",
        ),
        pytest.param(
            _SSO_OIDC_CREATE_TOKEN,
            _SSO_OIDC_CREATE_TOKEN_REDACTED,
            id="SSO OIDC CreateToken JSON -> tokens masked",
        ),
        pytest.param(
            _DESCRIBE_INSTANCES,
            _DESCRIBE_INSTANCES,
            id="response without credentials -> unchanged",
        ),
    ],
)
def test_redact_credentials_masks_temporary_credentials(body: bytes, expected: bytes) -> None:
    assert redact_credentials(body) == expected
