#!/usr/bin/env python3
# Copyright (C) 2023 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.


from collections.abc import Sequence
from dataclasses import dataclass
from enum import auto, Enum
from pathlib import Path
from typing import cast, Literal, TypedDict
from uuid import UUID

import jwt
import pydantic

from cmk.ccc import store
from cmk.crypto import MKCryptoException
from cmk.crypto.certificate import Certificate, CertificatePEM
from cmk.licensing.basics import entitlements, models
from cmk.licensing.basics.paths import get_verification_response_file_path


class InvalidVerificationResponse(ValueError):
    pass


class VerificationStatus(Enum):
    successful = auto()
    failed = auto()


class OperationalState(Enum):
    active = auto()
    confirmed_renewal = auto()
    suspended = auto()
    in_termination = auto()


class CheckmkEdition(Enum):
    cee = auto()
    cce = auto()
    cme = auto()
    cse = auto()


class RawAdditionalFeature(TypedDict):
    name: Literal["ntop", "virt1_appliance"]
    enabled: bool


class RawAdditionalLimitFeature(TypedDict):
    name: Literal["synthetic_monitoring"]
    enabled: bool
    limit: int


@dataclass(frozen=True)
class AdditionalFeature:
    name: Literal["ntop", "virt1_appliance"]
    enabled: bool

    def for_signature(self) -> RawAdditionalFeature:
        return RawAdditionalFeature(name=self.name, enabled=self.enabled)


@dataclass(frozen=True)
class AdditionalLimitFeature:
    name: Literal["synthetic_monitoring"]
    enabled: bool
    limit: int

    def for_signature(self) -> RawAdditionalLimitFeature:
        return RawAdditionalLimitFeature(name=self.name, enabled=self.enabled, limit=self.limit)


@dataclass(frozen=True)
class OriginalVerificationResponseMessage:
    """Original verification response message.

    Contains the original unmodified license verification response, both in form of a parsed message
    and an unparsed original byte string.

    Note that neither of the representations are authenticated. If you need to check the signature,
    use VerifiedResponse instead.
    """

    parsed: models.VerificationResponseMessage
    json_bytes: bytes


@dataclass(frozen=True)
class PlainVerificationResponse:
    """Decoded license verification response.

    Represents a received verification response message, including license state and limits. Note
    that the message is not authenticated at this point. If you need to check the signature, use
    VerifiedResponse instead.
    """

    request_id: UUID
    response_id: UUID
    created_at: int
    signature: bytes
    certificate: Certificate | None
    status: VerificationStatus
    message: str
    group_and_managed_services_use: bool
    reseller_name: str
    checkmk_edition: CheckmkEdition
    checkmk_max_version: str
    subscription_start_ts: int
    subscription_expiration_ts: int
    grace_period_after_expiration: int
    subscription_recurrence_unit: str
    subscription_auto_renewal: bool
    operational_state: OperationalState
    service_limit: int
    active_metric_series_limit: int
    unbound_license: bool
    additional_features: Sequence[AdditionalFeature | AdditionalLimitFeature]

    original_message: OriginalVerificationResponseMessage


def load_plain_verification_response(omd_root: Path) -> PlainVerificationResponse | None:
    if not (
        raw_dump := store.load_bytes_from_file(
            get_verification_response_file_path(omd_root), default=b"", debug=False
        )
    ):
        return None

    try:
        return parse_plain_verification_response(raw_dump)
    except (TypeError, ValueError, KeyError) as e:
        raise InvalidVerificationResponse(f"Failed to parse verification response: {e}") from e


def parse_plain_verification_response(raw: bytes) -> PlainVerificationResponse:
    try:
        parsed = models.VerificationResponseMessageAdapter.validate_json(raw)
    except pydantic.ValidationError as e:
        raise ValueError(f"Failed to parse verification response: {e}") from e
    match parsed:
        case models.VerificationResponseMessage50():
            return _convert_verification_response(parsed, raw)
        case _:
            return _convert_legacy_verification_response(parsed, raw)


def _convert_verification_response(
    parsed: models.VerificationResponseMessage50, raw: bytes
) -> PlainVerificationResponse:
    try:
        # Similarly to protocol versions <=3.2 we do not verify the signature at this point.
        # Signature verification only happens during license verification process.
        decoded_token = jwt.decode(parsed.license, options={"verify_signature": False})
        claims = models.VerificationResponseClaims50.model_validate(decoded_token)
        return PlainVerificationResponse(
            request_id=claims.request_id,
            response_id=claims.jti,
            created_at=claims.iat,
            signature=b"",
            certificate=None,
            status=VerificationStatus["successful"],
            message="",
            group_and_managed_services_use=claims.entitlements.group_and_managed_services_use,
            reseller_name=claims.entitlements.reseller_name,
            checkmk_edition=CheckmkEdition[claims.entitlements.checkmk_edition],
            checkmk_max_version="",
            subscription_start_ts=claims.entitlements.subscription_start_ts_sec,
            subscription_expiration_ts=claims.entitlements.subscription_expiration_ts_sec,
            grace_period_after_expiration=claims.entitlements.grace_period_after_expiration_sec,
            subscription_recurrence_unit=claims.entitlements.subscription_recurrence_unit,
            subscription_auto_renewal=claims.entitlements.subscription_auto_renewal,
            operational_state=OperationalState[claims.entitlements.operational_state],
            service_limit=claims.entitlements.service_limit,
            active_metric_series_limit=claims.entitlements.active_metric_series_limit,
            unbound_license=claims.entitlements.unbound_license,
            additional_features=_convert_additional_features(claims.entitlements),
            original_message=OriginalVerificationResponseMessage(parsed=parsed, json_bytes=raw),
        )
    except jwt.DecodeError as e:
        raise ValueError(f"Failed to decode license: {e}") from e


def _convert_additional_features(
    license_entitlements: entitlements.LicenseEntitlements,
) -> list[AdditionalFeature | AdditionalLimitFeature]:
    return [
        AdditionalFeature(name="ntop", enabled=license_entitlements.ntop_enabled),
        AdditionalFeature(
            name="virt1_appliance", enabled=license_entitlements.virt1_appliance_enabled
        ),
        AdditionalLimitFeature(
            name="synthetic_monitoring",
            enabled=license_entitlements.synthetic_monitoring_enabled,
            limit=license_entitlements.synthetic_monitoring_limit,
        ),
    ]


def _convert_legacy_verification_response(
    parsed: models.LegacyVerificationResponseMessage, raw: bytes
) -> PlainVerificationResponse:
    return PlainVerificationResponse(
        request_id=parsed.request_id,
        response_id=parsed.response_id,
        created_at=parsed.created_at,
        signature=parsed.signature,
        certificate=_load_certificate_pem(parsed.certificate),
        status=VerificationStatus[parsed.payload.status],
        message=parsed.payload.message,
        group_and_managed_services_use=parsed.payload.group_and_managed_services_use,
        reseller_name=parsed.payload.reseller_name,
        checkmk_edition=CheckmkEdition[parsed.payload.checkmk_edition],
        checkmk_max_version=parsed.payload.checkmk_max_version,
        subscription_start_ts=parsed.payload.subscription_start_ts,
        subscription_expiration_ts=parsed.payload.subscription_expiration_ts,
        grace_period_after_expiration=parsed.payload.grace_period_after_expiration,
        subscription_recurrence_unit=parsed.payload.subscription_recurrence_unit,
        subscription_auto_renewal=parsed.payload.subscription_auto_renewal,
        operational_state=OperationalState[parsed.payload.operational_state],
        service_limit=parsed.payload.service_limit,
        active_metric_series_limit=parsed.payload.active_metric_series_limit,
        unbound_license=parsed.payload.unbound_license,
        additional_features=parse_additional_features(parsed.payload.additional_features),
        original_message=OriginalVerificationResponseMessage(parsed=parsed, json_bytes=raw),
    )


def _load_certificate_pem(pem: str) -> Certificate:
    try:
        return Certificate.load_pem(CertificatePEM(pem))
    except MKCryptoException as e:
        raise ValueError("Failed to load certificate: %s" % e) from e


def parse_additional_features(
    raw_additional_features: Sequence[models.LegacyAdditionalFeatureUnion]
    | Sequence[models.LegacyAdditionalFeatureName20],
) -> Sequence[AdditionalFeature | AdditionalLimitFeature]:
    """
    >>> parse_additional_features([models.LegacyAdditionalFeature.model_validate({"name": "ntop", "enabled": True}), models.LegacyAdditionalFeature.model_validate({"name": "virt1_appliance", "enabled": False}), models.LegacyAdditionalFeature_SyntheticMonitoring.model_validate({"name": "synthetic_monitoring", "enabled": True, "limit": 1000})])
    [AdditionalFeature(name='ntop', enabled=True), AdditionalFeature(name='virt1_appliance', enabled=False), AdditionalLimitFeature(name='synthetic_monitoring', enabled=True, limit=1000)]
    >>> parse_additional_features([models.LegacyAdditionalFeature.model_validate({"name": "ntop", "enabled": False}), models.LegacyAdditionalFeature.model_validate({"name": "virt1_appliance", "enabled": True}), models.LegacyAdditionalFeature_SyntheticMonitoring.model_validate({"name": "synthetic_monitoring", "enabled": False, "limit": 0})])
    [AdditionalFeature(name='ntop', enabled=False), AdditionalFeature(name='virt1_appliance', enabled=True), AdditionalLimitFeature(name='synthetic_monitoring', enabled=False, limit=0)]
    >>> parse_additional_features([])
    []
    >>> parse_additional_features(["ntop"])
    [AdditionalFeature(name='ntop', enabled=True)]
    """
    if not raw_additional_features:
        return []
    if isinstance(raw_additional_features[0], str):
        return [
            AdditionalFeature(name=feature, enabled=True)
            for feature in cast(
                Sequence[models.LegacyAdditionalFeatureName20], raw_additional_features
            )
        ]
    # Since lists are homogenous, we have at this point a list of LegacyAdditionalFeature models.
    # However, mypy does not understand that, hence the cast is needed.
    features_by_name: dict[str, AdditionalFeature | AdditionalLimitFeature] = {}
    for raw_feature in cast(
        Sequence[models.LegacyAdditionalFeatureUnion],
        raw_additional_features,
    ):
        match raw_feature.name:
            case "ntop" | "virt1_appliance":
                features_by_name[raw_feature.name] = AdditionalFeature(
                    raw_feature.name, raw_feature.enabled
                )
            case "synthetic_monitoring":
                features_by_name[raw_feature.name] = AdditionalLimitFeature(
                    raw_feature.name, raw_feature.enabled, raw_feature.limit
                )
    return list(features_by_name.values())
