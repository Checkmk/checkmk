# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Pydantic models for parsing raw verification response JSON messages.

This file contains Pydantic models for license verification responses for all supported protocol
versions. The 5.0 version is the current latest version, and it was designed to require as little
modification as possible. The versions 2.0, 3.0 and 3.2 are the remaining legacy protocol versions
that all Checkmk sites will have to support for the foreseeable future for the reasons of backward
compatibility.

Note that all classes here are raw messages, and do not provide any integrity checks or feature
gating logic. For that, use a higher-level classes, such as VerificationResponse.
"""

import uuid
from collections.abc import Sequence
from typing import Annotated, Literal

import pydantic

from cmk.licensing.basics import entitlements

type VerificationStatus = Literal["successful", "failed"]

type OperationalState = Literal[
    "active",
    "confirmed_renewal",
    "suspended",
    "in_termination",
]

type LegacyAdditionalFeatureName20 = Literal["ntop", "virt1_appliance"]

type CheckmkEdition = Literal["cme", "cee", "cse", "cce"]


class LegacyAdditionalFeature(pydantic.BaseModel):
    name: LegacyAdditionalFeatureName20
    enabled: bool


class LegacyAdditionalFeature_SyntheticMonitoring(pydantic.BaseModel):
    name: Literal["synthetic_monitoring"]
    enabled: bool
    limit: int


type LegacyAdditionalFeatureUnion = Annotated[
    LegacyAdditionalFeature | LegacyAdditionalFeature_SyntheticMonitoring,
    pydantic.Field(discriminator="name"),
]


class LegacyServiceLimits20(pydantic.BaseModel):
    services: int


class BaseLegacyVerificationResponsePayload(pydantic.BaseModel):
    """Base class for all supported legacy verification response payloads

    Contains all the common field in all protocol versions < 5.0. This model should not be used
    directly; instead use one of the derived models that contain protocol version specific fields.
    """

    status: VerificationStatus
    message: str
    group_and_managed_services_use: bool
    reseller_name: str
    checkmk_edition: CheckmkEdition
    checkmk_max_version: str
    subscription_start_ts: int
    subscription_expiration_ts: int
    subscription_auto_renewal: bool
    operational_state: OperationalState
    unbound_license: bool


class LegacyVerificationResponsePayload20(BaseLegacyVerificationResponsePayload):
    """License verification response payload for protocol version 2.0.

    Contains fields in the 2.0 protocol version format, as well as assumed defaults for fields that
    have been absent in that protocol version.
    """

    limits: LegacyServiceLimits20
    additional_features: Sequence[LegacyAdditionalFeatureName20]

    @property
    def grace_period_after_expiration(self) -> int:
        return 2592000  # 30 days

    @property
    def subscription_recurrence_unit(self) -> str:
        return "yearly"

    @property
    def active_metric_series_limit(self) -> int:
        return self.limits.services

    @property
    def service_limit(self) -> int:
        return self.limits.services


class LegacyVerificationResponsePayload30(BaseLegacyVerificationResponsePayload):
    """License verification response payload for protocol version 3.0.

    Contains fields in the 3.0 protocol version format, as well as assumed defaults for fields that
    have been absent in that protocol version.
    """

    service_limit: int
    additional_features: Sequence[LegacyAdditionalFeatureUnion]

    @property
    def grace_period_after_expiration(self) -> int:
        return 2592000  # 30 days

    @property
    def subscription_recurrence_unit(self) -> str:
        return "yearly"

    @property
    def active_metric_series_limit(self) -> int:
        return self.service_limit


class LegacyVerificationResponsePayload32(BaseLegacyVerificationResponsePayload):
    """License verification response payload for protocol version 3.2.

    Contains fields in the 3.2 protocol version format."""

    service_limit: int
    grace_period_after_expiration: int
    subscription_recurrence_unit: str
    additional_features: Sequence[LegacyAdditionalFeatureUnion]
    active_metric_series_limit: int


class BaseLegacyVerificationResponseMessage(pydantic.BaseModel):
    """Base verification response message for protocol versions < 5.0.

    Contains all the common field in all protocol versions < 5.0. This model should not be used
    directly; instead use one of the derived models that contain protocol version specific fields.
    """

    request_id: uuid.UUID
    response_id: uuid.UUID
    created_at: int
    signature: pydantic.Base64Bytes
    certificate: str


class LegacyVerificationResponseMessage20(BaseLegacyVerificationResponseMessage):
    """Raw verification payload message for protocol version 2.0.

    This represents a raw JSON message parsed and type-checked for correctness for the given
    protocol version. Note that this message does not on its own perform any integrity checks. Use
    VerifiedResponse class if you need an authenticated verification response.
    """

    VERSION: Literal["2.0", "2.1"]
    payload: LegacyVerificationResponsePayload20


class LegacyVerificationResponseMessage30(BaseLegacyVerificationResponseMessage):
    """Raw verification payload message for protocol version 3.0.

    This represents a raw JSON message parsed and type-checked for correctness for the given
    protocol version. Note that this message does not on its own perform any integrity checks. Use
    VerifiedResponse class if you need an authenticated verification response.
    """

    VERSION: Literal["3.0", "3.1"]
    payload: LegacyVerificationResponsePayload30


class LegacyVerificationResponseMessage32(BaseLegacyVerificationResponseMessage):
    """Raw verification payload message for protocol version 3.2.

    This represents a raw JSON message parsed and type-checked for correctness for the given
    protocol version. Note that this message does not on its own perform any integrity checks. Use
    VerifiedResponse class if you need an authenticated verification response.
    """

    VERSION: Literal["3.2"]
    payload: LegacyVerificationResponsePayload32


class VerificationResponseMessage50(pydantic.BaseModel):
    """Raw verification payload message for protocol version 5.0.

    This represents a raw JSON message parsed and type-checked for correctness for the given
    protocol version. Note that this message does not on its own perform any integrity checks. Use
    VerifiedResponse class if you need an authenticated verification response.
    """

    VERSION: Literal["5.0"]
    license: str


class VerificationResponseClaims50(pydantic.BaseModel):
    """Claims contained in the license token in protocol version 5.0."""

    iss: Literal["license.checkmk.com"]
    sub: str
    jti: uuid.UUID
    iat: int
    protocol_version: Literal["5.0"]
    request_id: uuid.UUID
    instance_id: uuid.UUID
    entitlements: entitlements.LicenseEntitlements


type LegacyVerificationResponseMessage = (
    LegacyVerificationResponseMessage20
    | LegacyVerificationResponseMessage30
    | LegacyVerificationResponseMessage32
)

type VerificationResponseMessage = LegacyVerificationResponseMessage | VerificationResponseMessage50

VerificationResponseMessageAdapter = pydantic.TypeAdapter(
    Annotated[
        VerificationResponseMessage,
        pydantic.Field(discriminator="VERSION"),
    ]
)
