#!/usr/bin/env python3
# Copyright (C) 2025 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.

# mypy: disable-error-code="explicit-any"

from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any, override

from marshmallow import post_load, ValidationError
from marshmallow.fields import Tuple as TupleField
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from cmk import fields
from cmk.ccc import version
from cmk.gui import fields as gui_fields
from cmk.gui.agent_registration import CONNECTION_MODE_FIELD
from cmk.gui.fields.attributes import HostContactGroup
from cmk.gui.fields.base import BaseSchema
from cmk.gui.fields.definitions import CustomHostAttributesAndTagGroups
from cmk.gui.fields.utils import edition_field_description
from cmk.gui.openapi.api_endpoints.models.attribute_filter import EditorAttributeFilter
from cmk.gui.watolib.builtin_attributes import (
    HostAttributeAdditionalIPv4Addresses,
    HostAttributeAdditionalIPv6Addresses,
    HostAttributeAlias,
    HostAttributeDiscoveryFailed,
    HostAttributeIPv4Address,
    HostAttributeIPv6Address,
    HostAttributeLabels,
    HostAttributeLockedAttributes,
    HostAttributeLockedBy,
    HostAttributeManagementAddress,
    HostAttributeManagementIPMICredentials,
    HostAttributeManagementProtocol,
    HostAttributeManagementSNMPCommunity,
    HostAttributeMetaData,
    HostAttributeNetworkScan,
    HostAttributeNetworkScanResult,
    HostAttributeParents,
    HostAttributeSite,
    HostAttributeSNMPCommunity,
    HostAttributeWaitingForDiscovery,
)
from cmk.gui.watolib.groups import HostAttributeContactGroups
from cmk.licensing.basics.options import get_license_options
from cmk.ruleset_matcher.tags import BuiltinTagConfig, TagGroupID
from cmk.utils import paths

built_in_tag_group_config = BuiltinTagConfig()


def _get_valid_tag_ids(built_in_tag_group_id: TagGroupID) -> list[str | None]:
    tag_group = built_in_tag_group_config.get_tag_group(built_in_tag_group_id)
    assert tag_group is not None

    return [None if tag_id is None else str(tag_id) for tag_id in tag_group.get_tag_ids()]


RelayIDValidator = Callable[[str], bool]


class RelayField(fields.String):
    """A field representing the relay address."""

    default_error_messages = {
        "feature_not_licensed": "The relay feature is not enabled with your current license.",
        "no_such_relay": "The specified relay does not exist.",
    }

    def __init__(self, **kwargs: Any):
        kwargs["description"] = (
            f"{kwargs['description']} "
            "This field requires the relay feature, which must be enabled by your license."
        )
        super().__init__(**kwargs)

    @override
    def _validate(self, value: str) -> None:
        if not get_license_options(paths.omd_root, version.edition(paths.omd_root)).relay.enabled:
            raise self.make_error("feature_not_licensed")
        super()._validate(value)

        # FYI: The suppression was chosen to keep the logic of this method clear.
        # astrein: disable=module-layers
        from cmk.gui.nonfree.ultimate.relay.watolib.relay_config import (  # type: ignore[import-not-found,unused-ignore]  # ruff: ignore[import-outside-top-level]
            validate_relay_id,
        )

        if not validate_relay_id(value):
            raise self.make_error("no_such_relay")


class BaseHostTagGroup(BaseSchema):
    tag_address_family = fields.String(
        description="The IP address family of the host.",
        example="ip-v4-only",
        enum=_get_valid_tag_ids(TagGroupID("address_family")),
    )

    tag_agent = fields.String(
        description="Agent and API integrations",
        example="cmk-agent",
        enum=_get_valid_tag_ids(TagGroupID("agent")),
    )

    tag_snmp_ds = fields.String(
        description="The SNMP data source of the host.",
        example="snmp-v2",
        enum=_get_valid_tag_ids(TagGroupID("snmp_ds")),
    )

    tag_piggyback = fields.String(
        description="Use piggyback data for this host.",
        example="piggyback",
        enum=_get_valid_tag_ids(TagGroupID("piggyback")),
    )


_ATTRIBUTE_FILTER_ADAPTER: TypeAdapter[EditorAttributeFilter] = TypeAdapter(EditorAttributeFilter)


def _validate_attribute_filter(value: object) -> None:
    try:
        _ATTRIBUTE_FILTER_ADAPTER.validate_python(value)
    except PydanticValidationError as exc:
        raise ValidationError(
            [
                (
                    f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
                    if error["loc"]
                    else error["msg"]
                )
                for error in exc.errors()
            ]
        ) from exc


class HostNameLookupRuleSchema(BaseSchema):
    attribute_filter = fields.Dict(
        required=True,
        validate=_validate_attribute_filter,
        description="Selects the OpenTelemetry data of this rule: an OR of ANDs of optionally "
        "negated conditions, in the format of the attribute filter of the host_config endpoints. "
        "An empty AND selects no data.",
        example={
            "type": "equals",
            "key": {"kind": "resource", "name": "service.name"},
            "value": "frontend",
        },
    )

    @post_load
    def _store_canonical_filter(  # type: ignore[misc]
        self, data: Mapping[str, object], **_kwargs: object
    ) -> dict[str, object]:
        """Store the filter as the host_config endpoints do, without keys the filter ignores."""
        validated = _ATTRIBUTE_FILTER_ADAPTER.validate_python(data["attribute_filter"])
        return {**data, "attribute_filter": asdict(validated.to_internal())}


class MetricsAssociationConfig(BaseSchema):
    host_name_lookup_rules = fields.List(
        fields.Nested(HostNameLookupRuleSchema),
        required=True,
        description="One entry per host name lookup rule that produced this host. The host's "
        "series are the union of all rules. A host always has at least one rule.",
    )


class MetricsAssociationField(TupleField):
    """
    A custom field for Metrics Association that handles:
    1. The Tuple structure [String, Dict|None]
    2. Edition validation
    3. OpenAPI description injection
    """

    default_error_messages = {
        "edition_not_supported": "Metrics Association is not supported in this edition.",
    }

    def __init__(self, **kwargs: Any):
        self._supported_editions = {
            version.Edition.ULTIMATEMT,
            version.Edition.ULTIMATE,
            version.Edition.CLOUD,
        }
        updated_desc = edition_field_description(
            description=kwargs["description"],
            supported_editions=self._supported_editions,
        )

        # Ensure metadata dict exists and set the description there
        kwargs.setdefault("metadata", {})
        kwargs["metadata"]["description"] = updated_desc

        # Remove direct 'description' arg to avoid the "Multiple values/Deprecated" warning
        if "description" in kwargs:
            del kwargs["description"]

        tuple_structure = (
            fields.String(
                required=True,
                enum=["enabled", "disabled"],
                example="enabled",
                description="State of the association",
            ),
            fields.Nested(
                MetricsAssociationConfig,
                allow_none=True,
                description="Configuration object if enabled, otherwise null",
            ),
        )
        super().__init__(tuple_structure, **kwargs)

    @override
    def _validate(self, value: Any) -> None:
        if version.edition(paths.omd_root) not in self._supported_editions:
            raise self.make_error("edition_not_supported")
        super()._validate(value)


class BaseHostAttribute(BaseSchema):
    """Base class for all host attribute schemas."""

    alias = HostAttributeAlias().openapi_field()
    site = HostAttributeSite().openapi_field()
    parents = HostAttributeParents().openapi_field()

    contactgroups = fields.Nested(
        HostContactGroup,
        description=HostAttributeContactGroups().help(),
    )

    ipaddress = HostAttributeIPv4Address().openapi_field()
    ipv6address = HostAttributeIPv6Address().openapi_field()
    additional_ipv4addresses = HostAttributeAdditionalIPv4Addresses().openapi_field()
    additional_ipv6addresses = HostAttributeAdditionalIPv6Addresses().openapi_field()

    bake_agent_package = gui_fields.bake_agent_field()
    cmk_agent_connection = CONNECTION_MODE_FIELD
    snmp_community = HostAttributeSNMPCommunity().openapi_field()
    metrics_association = MetricsAssociationField(
        allow_none=True, description="Configuration for metrics association backend"
    )

    labels = HostAttributeLabels().openapi_field()
    waiting_for_discovery = HostAttributeWaitingForDiscovery().openapi_field()

    network_scan = HostAttributeNetworkScan().openapi_field()

    management_protocol = HostAttributeManagementProtocol().openapi_field()
    management_address = HostAttributeManagementAddress().openapi_field()
    management_snmp_community = HostAttributeManagementSNMPCommunity().openapi_field()
    management_ipmi_credentials = HostAttributeManagementIPMICredentials().openapi_field()

    locked_by = HostAttributeLockedBy().openapi_field()
    locked_attributes = HostAttributeLockedAttributes().openapi_field()
    inventory_failed = HostAttributeDiscoveryFailed().openapi_field()
    relay = RelayField(
        description="The relay ID through which this host is monitored, if not empty."
    )


class HostCreateAttribute(BaseHostAttribute, BaseHostTagGroup, CustomHostAttributesAndTagGroups):
    _raise_error_if_attribute_is_readonly = True


class HostViewAttribute(BaseHostAttribute, BaseHostTagGroup, CustomHostAttributesAndTagGroups):
    class Meta:
        dateformat = "iso8601"

    network_scan_result = HostAttributeNetworkScanResult().openapi_field()
    meta_data = HostAttributeMetaData().openapi_field()


class HostUpdateAttribute(BaseHostAttribute, BaseHostTagGroup, CustomHostAttributesAndTagGroups):
    _raise_error_if_attribute_is_readonly = True


class ClusterCreateAttribute(BaseHostAttribute, BaseHostTagGroup, CustomHostAttributesAndTagGroups):
    _raise_error_if_attribute_is_readonly = True
