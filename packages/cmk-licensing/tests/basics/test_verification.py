# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


import copy
import dataclasses
import json
import re
import uuid

import pytest

from cmk.crypto import certificate
from cmk.licensing.basics import models, verification

STATIC_TEST_CERT_PEM = """-----BEGIN CERTIFICATE-----
MIIDvDCCAyWgAwIBAgIUHMeaXj2awEj4ECme5CrxDYHzxxUwDQYJKoZIhvcNAQEN
BQAwKDEMMAoGA1UEAwwDZm9vMRgwFgYDVQQKDA9DaGVja21rIFRlc3RpbmcwHhcN
MjUwNzAzMTQxMDU2WhcNMjcwNzAzMTQxMDU2WjAoMQwwCgYDVQQDDANmb28xGDAW
BgNVBAoMD0NoZWNrbWsgVGVzdGluZzCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCC
AgoCggIBALLw6esK23awvG+fMF2WSg1vcGMW3t03yIFTnyQ9MYpRz+yv4BIdj4mY
NnNEo46EMOmfy/vg4W+2IKStIEphnAlq/tBe2/RRfthwqqPII+ethKFdzhweGxy4
jieHJIZOG+AW3ZBy7Z05YhIaCoDAhEUVCA9ybd1GZMQs6mpOiDn/i8m1CSmcn31P
ih/VY0UI4dei+8Fp7Azp0MEstH+GS+kxWj/5/SrhkRHxtipJqaB3AHlYHGySCtEp
MlQVwUS+Dz5WiM4OnRxedAcqEyBFa5mogzni1FUQnQTD7dxqpdKa14sls2FhdeZh
vXUyzTpunLw6FGOmGlvNc6Th+AdfnUD6gUg26uxeKK+PL+NanpCagz3Uf/mL6in5
fv+7lZM0rNEWgn6JXlHbBlxCxJf0IcDcE+ghMdiHHuyoJ/DoFiaIdFTkCMlJCMt/
+/EiO7SxwfCQBeIuXpRsWCWN9d3zm6U6TyKAupOuW4iGa8KnRxeKViI40OTIpt0F
P5Hfks+VYmzVyKjmpDcM8NBbLz9wlyyiHscE+Mcm6MAsYAdTe3Ltkqb1qVHzhTdf
mDenoGRenA9OlXGM9djhDsHM9BWUQzDNFpx6bPy0e8+Aya7YZnm6UB/Q4yQdTXG+
vnbiYtL9+HlP6LCmXVVYtkdYnjevyU4QOtxbUajOMyOBH53+NMZtAgMBAAGjXzBd
MAwGA1UdEwEB/wQCMAAwHQYDVR0OBBYEFISG6gVr2PfUsSgsiTMXkEz4hjRfMA4G
A1UdDwEB/wQEAwIHgDAeBgNVHREEFzAVghNsaWNlbnNlLmNoZWNrbWsuY29tMA0G
CSqGSIb3DQEBDQUAA4GBAAcWShP6+jtr46/XVdo+1csVoA3Vr1uE5sTsKqjD2zvZ
YKDD4bMyz72rP+9AguMUfjUPUQBCCf9yr0vVl319k7abugxAu2Cv1HFgxfImL21F
Gd8BoduJnhp+RyKE2rMf61VbBqx5yVW61b9PsqCTLODRLdWsrJzP7nbE+q5y7EuS
-----END CERTIFICATE-----
"""
STATIC_TEST_CERT = certificate.Certificate.load_pem(
    certificate.CertificatePEM(STATIC_TEST_CERT_PEM)
)

ALL_PROTOCOL_VERSIONS = ["2.0", "3.0", "3.2"]


TEST_VERIFICATION_RESPONSE_V3_2 = json.dumps(
    {
        "VERSION": "3.2",
        "certificate": STATIC_TEST_CERT_PEM,
        "created_at": 1795093935,
        "payload": {
            "active_metric_series_limit": 6969,
            "additional_features": [
                {"enabled": False, "name": "ntop"},
                {"enabled": False, "name": "virt1_appliance"},
                {"enabled": False, "limit": 0, "name": "synthetic_monitoring"},
            ],
            "checkmk_edition": "cme",
            "checkmk_max_version": "",
            "grace_period_after_expiration": 0,
            "group_and_managed_services_use": False,
            "message": "Thank you for uploading your license usage report.",
            "operational_state": "active",
            "reseller_name": "",
            "service_limit": 3000,
            "status": "successful",
            "subscription_auto_renewal": True,
            "subscription_expiration_ts": 1785196800,
            "subscription_recurrence_unit": "millenially",
            "subscription_start_ts": 1753660800,
            "unbound_license": False,
        },
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "signature": "dEaDBeeF",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V3_2_PARSED = models.LegacyVerificationResponseMessage32(
    VERSION="3.2",
    certificate=STATIC_TEST_CERT_PEM,
    created_at=1795093935,
    payload=models.LegacyVerificationResponsePayload32(
        active_metric_series_limit=6969,
        additional_features=[
            models.LegacyAdditionalFeature(name="ntop", enabled=False),
            models.LegacyAdditionalFeature(name="virt1_appliance", enabled=False),
            models.LegacyAdditionalFeature_SyntheticMonitoring(
                name="synthetic_monitoring", enabled=False, limit=0
            ),
        ],
        checkmk_edition="cme",
        checkmk_max_version="",
        grace_period_after_expiration=0,
        group_and_managed_services_use=False,
        message="Thank you for uploading your license usage report.",
        operational_state="active",
        reseller_name="",
        service_limit=3000,
        status="successful",
        subscription_auto_renewal=True,
        subscription_expiration_ts=1785196800,
        subscription_recurrence_unit="millenially",
        subscription_start_ts=1753660800,
        unbound_license=False,
    ),
    request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
    response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
    signature=b"dEaDBeeF",
)

TEST_VERIFICATION_RESPONSE_V3_0 = json.dumps(
    {
        "VERSION": "3.0",
        "certificate": STATIC_TEST_CERT_PEM,
        "created_at": 1795093935,
        "payload": {
            "additional_features": [
                {"enabled": False, "name": "ntop"},
                {"enabled": False, "name": "virt1_appliance"},
                {"enabled": True, "limit": 17, "name": "synthetic_monitoring"},
            ],
            "checkmk_edition": "cme",
            "checkmk_max_version": "",
            "group_and_managed_services_use": False,
            "message": "Thank you for uploading your license usage report.",
            "operational_state": "active",
            "reseller_name": "",
            "service_limit": 3000,
            "status": "successful",
            "subscription_auto_renewal": True,
            "subscription_expiration_ts": 1785196800,
            "subscription_start_ts": 1753660800,
            "unbound_license": False,
        },
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "signature": "dEaDBeeF",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V3_0_PARSED = models.LegacyVerificationResponseMessage30(
    VERSION="3.0",
    certificate=STATIC_TEST_CERT_PEM,
    created_at=1795093935,
    payload=models.LegacyVerificationResponsePayload30(
        additional_features=[
            models.LegacyAdditionalFeature(name="ntop", enabled=False),
            models.LegacyAdditionalFeature(name="virt1_appliance", enabled=False),
            models.LegacyAdditionalFeature_SyntheticMonitoring(
                name="synthetic_monitoring", enabled=True, limit=17
            ),
        ],
        checkmk_edition="cme",
        checkmk_max_version="",
        group_and_managed_services_use=False,
        message="Thank you for uploading your license usage report.",
        operational_state="active",
        reseller_name="",
        service_limit=3000,
        status="successful",
        subscription_auto_renewal=True,
        subscription_expiration_ts=1785196800,
        subscription_start_ts=1753660800,
        unbound_license=False,
    ),
    request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
    response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
    signature=b"dEaDBeeF",
)

TEST_VERIFICATION_RESPONSE_V3_1 = json.dumps(
    {
        "VERSION": "3.1",
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "created_at": 111368280,
        "signature": "",
        "certificate": STATIC_TEST_CERT_PEM,
        "payload": {
            "status": "successful",
            "message": "",
            "checkmk_edition": "cee",
            "checkmk_max_version": "",
            "group_and_managed_services_use": False,
            "reseller_name": "",
            "subscription_start_ts": 0,
            "subscription_expiration_ts": 100000,
            "subscription_auto_renewal": False,
            "operational_state": "active",
            "service_limit": 100,
            "unbound_license": False,
            "additional_features": [
                {"name": "ntop", "enabled": True},
                {"name": "virt1_appliance", "enabled": True},
                {"name": "synthetic_monitoring", "enabled": False, "limit": 30},
            ],
        },
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V3_1_PARSED = models.LegacyVerificationResponseMessage30(
    VERSION="3.1",
    request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
    response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
    created_at=111368280,
    signature=b"",
    certificate=STATIC_TEST_CERT_PEM,
    payload=models.LegacyVerificationResponsePayload30(
        status="successful",
        message="",
        checkmk_edition="cee",
        checkmk_max_version="",
        group_and_managed_services_use=False,
        reseller_name="",
        subscription_start_ts=0,
        subscription_expiration_ts=100000,
        subscription_auto_renewal=False,
        operational_state="active",
        service_limit=100,
        unbound_license=False,
        additional_features=[
            models.LegacyAdditionalFeature(name="ntop", enabled=True),
            models.LegacyAdditionalFeature(name="virt1_appliance", enabled=True),
            models.LegacyAdditionalFeature_SyntheticMonitoring(
                name="synthetic_monitoring", enabled=False, limit=30
            ),
        ],
    ),
)

TEST_VERIFICATION_RESPONSE_V2_0 = json.dumps(
    {
        "VERSION": "2.0",
        "certificate": STATIC_TEST_CERT_PEM,
        "created_at": 1795093935,
        "payload": {
            "additional_features": ["ntop", "virt1_appliance"],
            "checkmk_edition": "cme",
            "checkmk_max_version": "",
            "group_and_managed_services_use": True,
            "limits": {
                "services": 3000,
            },
            "message": "Thank you for uploading your license usage report.",
            "operational_state": "active",
            "reseller_name": "Bob Reseller Inc.",
            "status": "successful",
            "subscription_auto_renewal": True,
            "subscription_expiration_ts": 1785196800,
            "subscription_start_ts": 1753660800,
            "unbound_license": False,
        },
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "signature": "dEaDBeeF",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V2_0_PARSED = models.LegacyVerificationResponseMessage20(
    VERSION="2.0",
    certificate=STATIC_TEST_CERT_PEM,
    created_at=1795093935,
    payload=models.LegacyVerificationResponsePayload20(
        additional_features=["ntop", "virt1_appliance"],
        checkmk_edition="cme",
        checkmk_max_version="",
        group_and_managed_services_use=True,
        message="Thank you for uploading your license usage report.",
        operational_state="active",
        reseller_name="Bob Reseller Inc.",
        status="successful",
        subscription_auto_renewal=True,
        subscription_expiration_ts=1785196800,
        subscription_start_ts=1753660800,
        unbound_license=False,
        limits=models.LegacyServiceLimits20(services=3000),
    ),
    request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
    response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
    signature=b"dEaDBeeF",
)

TEST_VERIFICATION_RESPONSE_V2_0_WITH_DISABLED_FEATURE = json.dumps(
    {
        "VERSION": "2.0",
        "certificate": STATIC_TEST_CERT_PEM,
        "created_at": 1795093935,
        "payload": {
            "additional_features": ["ntop"],
            "checkmk_edition": "cme",
            "checkmk_max_version": "",
            "group_and_managed_services_use": True,
            "limits": {
                "services": 3000,
            },
            "message": "Thank you for uploading your license usage report.",
            "operational_state": "active",
            "reseller_name": "Bob Reseller Inc.",
            "status": "successful",
            "subscription_auto_renewal": True,
            "subscription_expiration_ts": 1785196800,
            "subscription_start_ts": 1753660800,
            "unbound_license": False,
        },
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "signature": "dEaDBeeF",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V2_0_WITH_DISABLED_FEATURE_PARSED = (
    models.LegacyVerificationResponseMessage20(
        VERSION="2.0",
        certificate=STATIC_TEST_CERT_PEM,
        created_at=1795093935,
        payload=models.LegacyVerificationResponsePayload20(
            additional_features=["ntop"],
            checkmk_edition="cme",
            checkmk_max_version="",
            group_and_managed_services_use=True,
            message="Thank you for uploading your license usage report.",
            operational_state="active",
            reseller_name="Bob Reseller Inc.",
            status="successful",
            subscription_auto_renewal=True,
            subscription_expiration_ts=1785196800,
            subscription_start_ts=1753660800,
            unbound_license=False,
            limits=models.LegacyServiceLimits20(services=3000),
        ),
        request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
        response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
        signature=b"dEaDBeeF",
    )
)

# Note: these verification responses do not contain valid certificates or signatures.
TEST_VERIFICATION_RESPONSE_V5_0 = json.dumps(
    {
        "VERSION": "5.0",
        "license": "eyJhbGciOiAiUlM1MTIiLCAidHlwIjogImNoZWNrbWstbGljZW5zZStqd3QiLCAieDVjIjogWyJjZXJ0aWZpY2F0ZStiYXNlNjQ9PSJdfQ==.eyJpc3MiOiAibGljZW5zZS5jaGVja21rLmNvbSIsICJzdWIiOiAiQ01LVEVTVDAwMCIsICJqdGkiOiAiN2ZhYTFiODAtNzYxYi00Y2MyLWI2ZTYtOTQ2MWQ1ZDYwM2E5IiwgImlhdCI6IDE3OTU1OTI0NzMsICJwcm90b2NvbF92ZXJzaW9uIjogIjUuMCIsICJyZXF1ZXN0X2lkIjogIjIwZjA1ODRhLTZiYzAtNGVhMS04YTA4LTM4YWIzMWJkMjMwOCIsICJpbnN0YW5jZV9pZCI6ICJhZjNjYWFiMy0zMDk1LTQ0NDQtYThiZS05MTc1YTE5YTJiNDIiLCAiZW50aXRsZW1lbnRzIjogeyJjaGVja21rX2VkaXRpb24iOiAiY21lIiwgIm9wZXJhdGlvbmFsX3N0YXRlIjogImFjdGl2ZSIsICJzZXJ2aWNlX2xpbWl0IjogMzAwMCwgImFjdGl2ZV9tZXRyaWNfc2VyaWVzX2xpbWl0IjogMzAwMCwgInVuYm91bmRfbGljZW5zZSI6IGZhbHNlLCAic3Vic2NyaXB0aW9uX3N0YXJ0X3RzX3NlYyI6IDE3NTM2NjA4MDAsICJzdWJzY3JpcHRpb25fZXhwaXJhdGlvbl90c19zZWMiOiAxODMwMjExMjAwLCAic3Vic2NyaXB0aW9uX2F1dG9fcmVuZXdhbCI6IHRydWUsICJzdWJzY3JpcHRpb25fcmVjdXJyZW5jZV91bml0IjogInllYXJseSIsICJncmFjZV9wZXJpb2RfYWZ0ZXJfZXhwaXJhdGlvbl9zZWMiOiAwLCAicmVzZWxsZXJfbmFtZSI6ICIiLCAiZ3JvdXBfYW5kX21hbmFnZWRfc2VydmljZXNfdXNlIjogZmFsc2UsICJudG9wL2VuYWJsZWQiOiBmYWxzZSwgInZpcnQxX2FwcGxpYW5jZS9lbmFibGVkIjogZmFsc2UsICJzeW50aGV0aWNfbW9uaXRvcmluZy9lbmFibGVkIjogZmFsc2UsICJzeW50aGV0aWNfbW9uaXRvcmluZy9saW1pdCI6IDB9fQ==.c2lnbmF0dXJl",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V5_0_PARSED = models.VerificationResponseMessage50(
    VERSION="5.0",
    license="eyJhbGciOiAiUlM1MTIiLCAidHlwIjogImNoZWNrbWstbGljZW5zZStqd3QiLCAieDVjIjogWyJjZXJ0aWZpY2F0ZStiYXNlNjQ9PSJdfQ==.eyJpc3MiOiAibGljZW5zZS5jaGVja21rLmNvbSIsICJzdWIiOiAiQ01LVEVTVDAwMCIsICJqdGkiOiAiN2ZhYTFiODAtNzYxYi00Y2MyLWI2ZTYtOTQ2MWQ1ZDYwM2E5IiwgImlhdCI6IDE3OTU1OTI0NzMsICJwcm90b2NvbF92ZXJzaW9uIjogIjUuMCIsICJyZXF1ZXN0X2lkIjogIjIwZjA1ODRhLTZiYzAtNGVhMS04YTA4LTM4YWIzMWJkMjMwOCIsICJpbnN0YW5jZV9pZCI6ICJhZjNjYWFiMy0zMDk1LTQ0NDQtYThiZS05MTc1YTE5YTJiNDIiLCAiZW50aXRsZW1lbnRzIjogeyJjaGVja21rX2VkaXRpb24iOiAiY21lIiwgIm9wZXJhdGlvbmFsX3N0YXRlIjogImFjdGl2ZSIsICJzZXJ2aWNlX2xpbWl0IjogMzAwMCwgImFjdGl2ZV9tZXRyaWNfc2VyaWVzX2xpbWl0IjogMzAwMCwgInVuYm91bmRfbGljZW5zZSI6IGZhbHNlLCAic3Vic2NyaXB0aW9uX3N0YXJ0X3RzX3NlYyI6IDE3NTM2NjA4MDAsICJzdWJzY3JpcHRpb25fZXhwaXJhdGlvbl90c19zZWMiOiAxODMwMjExMjAwLCAic3Vic2NyaXB0aW9uX2F1dG9fcmVuZXdhbCI6IHRydWUsICJzdWJzY3JpcHRpb25fcmVjdXJyZW5jZV91bml0IjogInllYXJseSIsICJncmFjZV9wZXJpb2RfYWZ0ZXJfZXhwaXJhdGlvbl9zZWMiOiAwLCAicmVzZWxsZXJfbmFtZSI6ICIiLCAiZ3JvdXBfYW5kX21hbmFnZWRfc2VydmljZXNfdXNlIjogZmFsc2UsICJudG9wL2VuYWJsZWQiOiBmYWxzZSwgInZpcnQxX2FwcGxpYW5jZS9lbmFibGVkIjogZmFsc2UsICJzeW50aGV0aWNfbW9uaXRvcmluZy9lbmFibGVkIjogZmFsc2UsICJzeW50aGV0aWNfbW9uaXRvcmluZy9saW1pdCI6IDB9fQ==.c2lnbmF0dXJl",
)
TEST_VERIFICATION_RESPONSE_V5_0_WITH_ALL_FEATURES_ENABLED = json.dumps(
    {
        "VERSION": "5.0",
        "license": "eyJhbGciOiAiUlM1MTIiLCAidHlwIjogImNoZWNrbWstbGljZW5zZStqd3QiLCAieDVjIjogWyJjZXJ0aWZpY2F0ZStiYXNlNjQ9PSJdfQ==.eyJpc3MiOiAibGljZW5zZS5jaGVja21rLmNvbSIsICJzdWIiOiAiQ01LVEVTVDAwMCIsICJqdGkiOiAiN2ZhYTFiODAtNzYxYi00Y2MyLWI2ZTYtOTQ2MWQ1ZDYwM2E5IiwgImlhdCI6IDE3OTU1OTI0NzMsICJwcm90b2NvbF92ZXJzaW9uIjogIjUuMCIsICJyZXF1ZXN0X2lkIjogIjIwZjA1ODRhLTZiYzAtNGVhMS04YTA4LTM4YWIzMWJkMjMwOCIsICJpbnN0YW5jZV9pZCI6ICJhZjNjYWFiMy0zMDk1LTQ0NDQtYThiZS05MTc1YTE5YTJiNDIiLCAiZW50aXRsZW1lbnRzIjogeyJjaGVja21rX2VkaXRpb24iOiAiY21lIiwgIm9wZXJhdGlvbmFsX3N0YXRlIjogImFjdGl2ZSIsICJzZXJ2aWNlX2xpbWl0IjogMzAwMCwgImFjdGl2ZV9tZXRyaWNfc2VyaWVzX2xpbWl0IjogMzAwMCwgInVuYm91bmRfbGljZW5zZSI6IGZhbHNlLCAic3Vic2NyaXB0aW9uX3N0YXJ0X3RzX3NlYyI6IDE3NTM2NjA4MDAsICJzdWJzY3JpcHRpb25fZXhwaXJhdGlvbl90c19zZWMiOiAxODMwMjExMjAwLCAic3Vic2NyaXB0aW9uX2F1dG9fcmVuZXdhbCI6IHRydWUsICJzdWJzY3JpcHRpb25fcmVjdXJyZW5jZV91bml0IjogInllYXJseSIsICJncmFjZV9wZXJpb2RfYWZ0ZXJfZXhwaXJhdGlvbl9zZWMiOiAwLCAicmVzZWxsZXJfbmFtZSI6ICIiLCAiZ3JvdXBfYW5kX21hbmFnZWRfc2VydmljZXNfdXNlIjogZmFsc2UsICJudG9wL2VuYWJsZWQiOiB0cnVlLCAidmlydDFfYXBwbGlhbmNlL2VuYWJsZWQiOiB0cnVlLCAic3ludGhldGljX21vbml0b3JpbmcvZW5hYmxlZCI6IHRydWUsICJzeW50aGV0aWNfbW9uaXRvcmluZy9saW1pdCI6IDEwMDUwMH19.c2lnbmF0dXJl",
    }
).encode("utf-8")
TEST_VERIFICATION_RESPONSE_V5_0_WITH_ALL_FEATURES_ENABLED_PARSED = models.VerificationResponseMessage50(
    VERSION="5.0",
    license="eyJhbGciOiAiUlM1MTIiLCAidHlwIjogImNoZWNrbWstbGljZW5zZStqd3QiLCAieDVjIjogWyJjZXJ0aWZpY2F0ZStiYXNlNjQ9PSJdfQ==.eyJpc3MiOiAibGljZW5zZS5jaGVja21rLmNvbSIsICJzdWIiOiAiQ01LVEVTVDAwMCIsICJqdGkiOiAiN2ZhYTFiODAtNzYxYi00Y2MyLWI2ZTYtOTQ2MWQ1ZDYwM2E5IiwgImlhdCI6IDE3OTU1OTI0NzMsICJwcm90b2NvbF92ZXJzaW9uIjogIjUuMCIsICJyZXF1ZXN0X2lkIjogIjIwZjA1ODRhLTZiYzAtNGVhMS04YTA4LTM4YWIzMWJkMjMwOCIsICJpbnN0YW5jZV9pZCI6ICJhZjNjYWFiMy0zMDk1LTQ0NDQtYThiZS05MTc1YTE5YTJiNDIiLCAiZW50aXRsZW1lbnRzIjogeyJjaGVja21rX2VkaXRpb24iOiAiY21lIiwgIm9wZXJhdGlvbmFsX3N0YXRlIjogImFjdGl2ZSIsICJzZXJ2aWNlX2xpbWl0IjogMzAwMCwgImFjdGl2ZV9tZXRyaWNfc2VyaWVzX2xpbWl0IjogMzAwMCwgInVuYm91bmRfbGljZW5zZSI6IGZhbHNlLCAic3Vic2NyaXB0aW9uX3N0YXJ0X3RzX3NlYyI6IDE3NTM2NjA4MDAsICJzdWJzY3JpcHRpb25fZXhwaXJhdGlvbl90c19zZWMiOiAxODMwMjExMjAwLCAic3Vic2NyaXB0aW9uX2F1dG9fcmVuZXdhbCI6IHRydWUsICJzdWJzY3JpcHRpb25fcmVjdXJyZW5jZV91bml0IjogInllYXJseSIsICJncmFjZV9wZXJpb2RfYWZ0ZXJfZXhwaXJhdGlvbl9zZWMiOiAwLCAicmVzZWxsZXJfbmFtZSI6ICIiLCAiZ3JvdXBfYW5kX21hbmFnZWRfc2VydmljZXNfdXNlIjogZmFsc2UsICJudG9wL2VuYWJsZWQiOiB0cnVlLCAidmlydDFfYXBwbGlhbmNlL2VuYWJsZWQiOiB0cnVlLCAic3ludGhldGljX21vbml0b3JpbmcvZW5hYmxlZCI6IHRydWUsICJzeW50aGV0aWNfbW9uaXRvcmluZy9saW1pdCI6IDEwMDUwMH19.c2lnbmF0dXJl",
)


@pytest.mark.parametrize(
    "raw_message, expected_response",
    [
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V5_0,
            verification.PlainVerificationResponse(
                certificate=None,
                created_at=1795592473,
                active_metric_series_limit=3000,
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=0,
                group_and_managed_services_use=False,
                message="",
                operational_state=verification.OperationalState.active,
                reseller_name="",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1830211200,
                subscription_recurrence_unit="yearly",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("20f0584a-6bc0-4ea1-8a08-38ab31bd2308"),
                response_id=uuid.UUID("7faa1b80-761b-4cc2-b6e6-9461d5d603a9"),
                signature=b"",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V5_0,
                    parsed=TEST_VERIFICATION_RESPONSE_V5_0_PARSED,
                ),
                additional_features=[
                    verification.AdditionalFeature(
                        name="ntop",
                        enabled=False,
                    ),
                    verification.AdditionalFeature(
                        name="virt1_appliance",
                        enabled=False,
                    ),
                    verification.AdditionalLimitFeature(
                        name="synthetic_monitoring",
                        enabled=False,
                        limit=0,
                    ),
                ],
            ),
            id="protocol_v5_0",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V5_0_WITH_ALL_FEATURES_ENABLED,
            verification.PlainVerificationResponse(
                certificate=None,
                created_at=1795592473,
                active_metric_series_limit=3000,
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=0,
                group_and_managed_services_use=False,
                message="",
                operational_state=verification.OperationalState.active,
                reseller_name="",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1830211200,
                subscription_recurrence_unit="yearly",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("20f0584a-6bc0-4ea1-8a08-38ab31bd2308"),
                response_id=uuid.UUID("7faa1b80-761b-4cc2-b6e6-9461d5d603a9"),
                signature=b"",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V5_0_WITH_ALL_FEATURES_ENABLED,
                    parsed=TEST_VERIFICATION_RESPONSE_V5_0_WITH_ALL_FEATURES_ENABLED_PARSED,
                ),
                additional_features=[
                    verification.AdditionalFeature(
                        name="ntop",
                        enabled=True,
                    ),
                    verification.AdditionalFeature(
                        name="virt1_appliance",
                        enabled=True,
                    ),
                    verification.AdditionalLimitFeature(
                        name="synthetic_monitoring",
                        enabled=True,
                        limit=100500,
                    ),
                ],
            ),
            id="protocol_v5_0_all_features_enabled",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V3_2,
            verification.PlainVerificationResponse(
                certificate=STATIC_TEST_CERT,
                created_at=1795093935,
                active_metric_series_limit=6969,
                additional_features=[
                    verification.AdditionalFeature(name="ntop", enabled=False),
                    verification.AdditionalFeature(name="virt1_appliance", enabled=False),
                    verification.AdditionalLimitFeature(
                        name="synthetic_monitoring", enabled=False, limit=0
                    ),
                ],
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=0,
                group_and_managed_services_use=False,
                message="Thank you for uploading your license usage report.",
                operational_state=verification.OperationalState.active,
                reseller_name="",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1785196800,
                subscription_recurrence_unit="millenially",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
                response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
                signature=b"tF\x83\x05\xe7\x85",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V3_2,
                    parsed=TEST_VERIFICATION_RESPONSE_V3_2_PARSED,
                ),
            ),
            id="protocol_v3_2",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V3_1,
            verification.PlainVerificationResponse(
                certificate=STATIC_TEST_CERT,
                request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
                response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
                created_at=111368280,
                signature=b"",
                status=verification.VerificationStatus.successful,
                message="",
                group_and_managed_services_use=False,
                reseller_name="",
                checkmk_edition=verification.CheckmkEdition.cee,
                checkmk_max_version="",
                subscription_start_ts=0,
                subscription_expiration_ts=100000,
                grace_period_after_expiration=2592000,
                subscription_recurrence_unit="yearly",
                subscription_auto_renewal=False,
                operational_state=verification.OperationalState.active,
                service_limit=100,
                active_metric_series_limit=100,
                unbound_license=False,
                additional_features=[
                    verification.AdditionalFeature(name="ntop", enabled=True),
                    verification.AdditionalFeature(name="virt1_appliance", enabled=True),
                    verification.AdditionalLimitFeature(
                        name="synthetic_monitoring", enabled=False, limit=30
                    ),
                ],
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V3_1,
                    parsed=TEST_VERIFICATION_RESPONSE_V3_1_PARSED,
                ),
            ),
            id="protocol_v3_1",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V3_0,
            verification.PlainVerificationResponse(
                certificate=STATIC_TEST_CERT,
                created_at=1795093935,
                active_metric_series_limit=3000,
                additional_features=[
                    verification.AdditionalFeature(name="ntop", enabled=False),
                    verification.AdditionalFeature(name="virt1_appliance", enabled=False),
                    verification.AdditionalLimitFeature(
                        name="synthetic_monitoring", enabled=True, limit=17
                    ),
                ],
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=2592000,
                group_and_managed_services_use=False,
                message="Thank you for uploading your license usage report.",
                operational_state=verification.OperationalState.active,
                reseller_name="",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1785196800,
                subscription_recurrence_unit="yearly",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
                response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
                signature=b"tF\x83\x05\xe7\x85",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V3_0,
                    parsed=TEST_VERIFICATION_RESPONSE_V3_0_PARSED,
                ),
            ),
            id="protocol_v3_0",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V2_0,
            verification.PlainVerificationResponse(
                certificate=STATIC_TEST_CERT,
                created_at=1795093935,
                active_metric_series_limit=3000,
                additional_features=[
                    verification.AdditionalFeature(name="ntop", enabled=True),
                    verification.AdditionalFeature(name="virt1_appliance", enabled=True),
                ],
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=2592000,
                group_and_managed_services_use=True,
                message="Thank you for uploading your license usage report.",
                operational_state=verification.OperationalState.active,
                reseller_name="Bob Reseller Inc.",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1785196800,
                subscription_recurrence_unit="yearly",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
                response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
                signature=b"tF\x83\x05\xe7\x85",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V2_0,
                    parsed=TEST_VERIFICATION_RESPONSE_V2_0_PARSED,
                ),
            ),
            id="protocol_v2_0",
        ),
        pytest.param(
            TEST_VERIFICATION_RESPONSE_V2_0_WITH_DISABLED_FEATURE,
            verification.PlainVerificationResponse(
                certificate=STATIC_TEST_CERT,
                created_at=1795093935,
                active_metric_series_limit=3000,
                additional_features=[
                    verification.AdditionalFeature(name="ntop", enabled=True),
                ],
                checkmk_edition=verification.CheckmkEdition.cme,
                checkmk_max_version="",
                grace_period_after_expiration=2592000,
                group_and_managed_services_use=True,
                message="Thank you for uploading your license usage report.",
                operational_state=verification.OperationalState.active,
                reseller_name="Bob Reseller Inc.",
                service_limit=3000,
                status=verification.VerificationStatus.successful,
                subscription_auto_renewal=True,
                subscription_expiration_ts=1785196800,
                subscription_recurrence_unit="yearly",
                subscription_start_ts=1753660800,
                unbound_license=False,
                request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
                response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
                signature=b"tF\x83\x05\xe7\x85",
                original_message=verification.OriginalVerificationResponseMessage(
                    json_bytes=TEST_VERIFICATION_RESPONSE_V2_0_WITH_DISABLED_FEATURE,
                    parsed=TEST_VERIFICATION_RESPONSE_V2_0_WITH_DISABLED_FEATURE_PARSED,
                ),
            ),
            id="protocol_v2_0_with_single_feature",
        ),
    ],
)
def test_parse_plain_verification_response(
    raw_message: bytes,
    expected_response: verification.PlainVerificationResponse,
) -> None:
    response = verification.parse_plain_verification_response(raw_message)

    # Check certificate separately because it does not support equality.
    if expected_response.certificate:
        assert response.certificate
        assert response.certificate.dump_pem().str == expected_response.certificate.dump_pem().str
    else:
        assert response.certificate is None
    response = dataclasses.replace(response, certificate=expected_response.certificate)
    assert response == expected_response


def test_parse_plain_verification_response_not_a_dict() -> None:
    with pytest.raises(ValueError):
        verification.parse_plain_verification_response(b"not a dict")


@pytest.mark.parametrize("version", ALL_PROTOCOL_VERSIONS)
def test_parse_plain_verification_response_payload_missing(version: str) -> None:
    with pytest.raises(ValueError):
        verification.parse_plain_verification_response(
            json.dumps({"VERSION": version}).encode("utf-8")
        )


@pytest.mark.parametrize("version", ALL_PROTOCOL_VERSIONS)
def test_parse_plain_verification_response_payload_not_a_dict(version: str) -> None:
    with pytest.raises(ValueError):
        verification.parse_plain_verification_response(
            json.dumps({"VERSION": version, "payload": ""}).encode("utf-8")
        )


def test_parse_plain_verification_response_protocol_version_too_old() -> None:
    raw_response = b"""{
        "VERSION": "1.0",
        "certificate": STATIC_TEST_CERT_PEM,
        "created_at": 1795093935,
        "payload": {
            "additional_features": ["ntop", "virt1_appliance"],
            "checkmk_edition": "cme",
            "checkmk_max_version": "",
            "group_and_managed_services_use": True,
            "limits": {
                "services": 3000,
            },
            "message": "Thank you for uploading your license usage report.",
            "operational_state": "active",
            "reseller_name": "Bob Reseller Inc.",
            "status": "successful",
            "subscription_auto_renewal": True,
            "subscription_expiration_ts": 1785196800,
            "subscription_start_ts": 1753660800,
            "unbound_license": False,
        },
        "request_id": "45c7fcba-7c67-11f1-8d8b-325096b39f47",
        "response_id": "587d0c9b-c9dd-480f-b835-dd830afba72d",
        "signature": "dEaDBeeF",
    }"""
    with pytest.raises(ValueError):
        verification.parse_plain_verification_response(raw_response)


def test_parse_plain_verification_response_missing_key_v2_0() -> None:
    base_response = json.loads(TEST_VERIFICATION_RESPONSE_V2_0)
    for missing_key in base_response:
        if missing_key in ("VERSION", "payload"):
            continue
        response = copy.deepcopy(base_response)
        del response[missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))
    for missing_key in base_response["payload"]:
        response = copy.deepcopy(base_response)
        del response["payload"][missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


def test_parse_plain_verification_response_missing_key_v3_0() -> None:
    base_response = json.loads(TEST_VERIFICATION_RESPONSE_V3_0)
    for missing_key in base_response:
        if missing_key in ("VERSION", "payload"):
            continue
        response = copy.deepcopy(base_response)
        del response[missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))
    for missing_key in base_response["payload"]:
        response = copy.deepcopy(base_response)
        del response["payload"][missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


def test_parse_plain_verification_response_missing_key_v3_2() -> None:
    base_response = json.loads(TEST_VERIFICATION_RESPONSE_V3_2)
    for missing_key in base_response:
        if missing_key in ("VERSION", "payload"):
            continue
        response = copy.deepcopy(base_response)
        del response[missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))
    for missing_key in base_response["payload"]:
        response = copy.deepcopy(base_response)
        del response["payload"][missing_key]
        with pytest.raises(ValueError, match=re.escape(missing_key)):
            verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
@pytest.mark.parametrize(
    "additional_features",
    [
        pytest.param("str", id="wrong-type-string"),
        pytest.param({}, id="wrong-type-object"),
        pytest.param(
            ["str"],
            id="wrong-additional-feature-type-str",
        ),
        pytest.param(
            [[]],
            id="wrong-additional-feature-type-list",
        ),
        pytest.param([{"enabled": True}], id="missing-name"),
        pytest.param([{"name": 17, "enabled": True}], id="wrong-name-type"),
        pytest.param([{"name": "ntop"}], id="missing-enabled"),
        pytest.param(
            [{"name": "ntop", "enabled": "string"}],
            id="wrong-enabled-type",
        ),
        pytest.param(
            [{"name": "unknown", "enabled": True}],
            id="unknown-name",
        ),
        pytest.param(
            [{"name": "synthetic_monitoring", "enabled": True}],
            id="no-synthetic-monitoring-limit",
        ),
        pytest.param(
            [{"name": "synthetic_monitoring", "enabled": True, "limit": "one"}],
            id="wrong-synthetic-monitoring-limit",
        ),
    ],
)
def test_parse_plain_verification_response_bad_additional_features(
    base_response: bytes,
    additional_features: object,
) -> None:
    response = json.loads(base_response)
    response["payload"]["additional_features"] = additional_features

    with pytest.raises(ValueError, match=r"additional.feature"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_request_id(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["request_id"] = "I'm a string :)"

    with pytest.raises(ValueError, match=r"request_id"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_response_id(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["response_id"] = "I'm a string :)"

    with pytest.raises(ValueError, match=r"response_id"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_certificate(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["certificate"] = "not a PEM"

    with pytest.raises(ValueError, match=r"certificate"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_signature(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["signature"] = "not a base64: !@#@#$%"

    with pytest.raises(ValueError, match=r"signature"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_status(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["payload"]["status"] = "meh"

    with pytest.raises(ValueError, match=r"status"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_edition(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["payload"]["checkmk_edition"] = "For Workgroups™"

    with pytest.raises(ValueError, match=r"checkmk_edition"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(
    "base_response",
    [
        pytest.param(TEST_VERIFICATION_RESPONSE_V2_0, id="2.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_0, id="3.0"),
        pytest.param(TEST_VERIFICATION_RESPONSE_V3_2, id="3.2"),
    ],
)
def test_parse_plain_verification_response_invalid_operational_state(
    base_response: bytes,
) -> None:
    response = json.loads(base_response)
    response["payload"]["operational_state"] = "not-a-valid-state"

    with pytest.raises(ValueError, match=r"operational_state"):
        verification.parse_plain_verification_response(json.dumps(response).encode("utf-8"))


@pytest.mark.parametrize(["licensed_edition"], [["cee"], ["cce"], ["cme"], ["cse"]])
@pytest.mark.parametrize(["status"], [["successful"], ["failed"]])
@pytest.mark.parametrize(
    ["operational_state"],
    [["active"], ["confirmed_renewal"], ["suspended"], ["in_termination"]],
)
def test_parse_plain_verification_response_various_params(
    licensed_edition: str,
    status: str,
    operational_state: str,
) -> None:
    response = copy.deepcopy(json.loads(TEST_VERIFICATION_RESPONSE_V3_2))
    response["payload"]["checkmk_edition"] = licensed_edition
    response["payload"]["status"] = status
    response["payload"]["operational_state"] = operational_state
    response_bytes = json.dumps(response).encode("utf-8")
    response_parsed = TEST_VERIFICATION_RESPONSE_V3_2_PARSED.model_copy(
        update={
            "payload": TEST_VERIFICATION_RESPONSE_V3_2_PARSED.payload.model_copy(
                update={
                    "checkmk_edition": licensed_edition,
                    "status": status,
                    "operational_state": operational_state,
                }
            ),
        }
    )
    expected_verification_response = verification.PlainVerificationResponse(
        certificate=STATIC_TEST_CERT,
        created_at=1795093935,
        active_metric_series_limit=6969,
        additional_features=[
            verification.AdditionalFeature(name="ntop", enabled=False),
            verification.AdditionalFeature(name="virt1_appliance", enabled=False),
            verification.AdditionalLimitFeature(
                name="synthetic_monitoring", enabled=False, limit=0
            ),
        ],
        checkmk_edition=verification.CheckmkEdition[licensed_edition],
        checkmk_max_version="",
        grace_period_after_expiration=0,
        group_and_managed_services_use=False,
        message="Thank you for uploading your license usage report.",
        operational_state=verification.OperationalState[operational_state],
        reseller_name="",
        service_limit=3000,
        status=verification.VerificationStatus[status],
        subscription_auto_renewal=True,
        subscription_expiration_ts=1785196800,
        subscription_recurrence_unit="millenially",
        subscription_start_ts=1753660800,
        unbound_license=False,
        request_id=uuid.UUID("45c7fcba-7c67-11f1-8d8b-325096b39f47"),
        response_id=uuid.UUID("587d0c9b-c9dd-480f-b835-dd830afba72d"),
        signature=b"tF\x83\x05\xe7\x85",
        original_message=verification.OriginalVerificationResponseMessage(
            json_bytes=response_bytes,
            parsed=response_parsed,
        ),
    )

    actual_verification_response = verification.parse_plain_verification_response(
        json.dumps(response).encode("utf-8")
    )

    # Check certificate separately because it does not support equality.
    assert actual_verification_response.certificate and expected_verification_response.certificate
    assert (
        actual_verification_response.certificate.dump_pem().str
        == expected_verification_response.certificate.dump_pem().str
    )
    response_without_certificate = dataclasses.replace(
        actual_verification_response, certificate=expected_verification_response.certificate
    )
    assert response_without_certificate == expected_verification_response


@pytest.mark.parametrize(
    "raw_array,expected_result",
    [
        (
            [
                models.LegacyAdditionalFeature.model_validate({"name": "ntop", "enabled": True}),
                models.LegacyAdditionalFeature.model_validate(
                    {"name": "virt1_appliance", "enabled": False}
                ),
                models.LegacyAdditionalFeature_SyntheticMonitoring.model_validate(
                    {"name": "synthetic_monitoring", "enabled": True, "limit": 1000}
                ),
            ],
            [
                verification.AdditionalFeature(name="ntop", enabled=True),
                verification.AdditionalFeature(name="virt1_appliance", enabled=False),
                verification.AdditionalLimitFeature(
                    name="synthetic_monitoring", enabled=True, limit=1000
                ),
            ],
        ),
        (
            [
                models.LegacyAdditionalFeature.model_validate({"name": "ntop", "enabled": False}),
                models.LegacyAdditionalFeature.model_validate(
                    {"name": "virt1_appliance", "enabled": True}
                ),
                models.LegacyAdditionalFeature_SyntheticMonitoring.model_validate(
                    {"name": "synthetic_monitoring", "enabled": False, "limit": 0}
                ),
            ],
            [
                verification.AdditionalFeature(name="ntop", enabled=False),
                verification.AdditionalFeature(name="virt1_appliance", enabled=True),
                verification.AdditionalLimitFeature(
                    name="synthetic_monitoring", enabled=False, limit=0
                ),
            ],
        ),
        ([], []),
        (["ntop"], [verification.AdditionalFeature(name="ntop", enabled=True)]),
    ],
)
def test_parse_additional_features(
    raw_array: list[
        models.LegacyAdditionalFeature | models.LegacyAdditionalFeature_SyntheticMonitoring
    ]
    | list[models.LegacyAdditionalFeatureName20],
    expected_result: list[verification.AdditionalFeature | verification.AdditionalLimitFeature],
) -> None:
    assert verification.parse_additional_features(raw_array) == expected_result
