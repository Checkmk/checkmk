#!/usr/bin/env python3
# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
from collections.abc import Sequence, Set
from http import HTTPStatus
from typing import Annotated, Self

from annotated_types import Interval
from pydantic import PlainValidator, ValidationError

from cmk.ccc.site import SiteId
from cmk.gui import sites
from cmk.gui.graphing import registered_perfometers
from cmk.gui.monitor.shared import custom_icons, CustomIcon
from cmk.gui.monitor.site_scope import unsupported_sites
from cmk.gui.openapi.framework import (
    ApiContext,
    APIVersion,
    EndpointBehavior,
    EndpointDoc,
    EndpointHandler,
    EndpointMetadata,
    EndpointPermissions,
    PathParam,
    QueryParam,
    VersionedEndpoint,
)
from cmk.gui.openapi.framework.model import api_field, api_model, ApiOmitted
from cmk.gui.openapi.framework.model.common_fields import AnnotatedHostName
from cmk.gui.openapi.framework.model.converter import SiteIdConverter, TypedPlainValidator
from cmk.gui.openapi.utils import ProblemException
from cmk.livestatus_client import SiteConfigurations
from cmk.web.utils import permission_verification as permissions

from .._exceptions import HostNotFoundError, InvalidServiceFilterError
from .._impl import LiveStatusHostServicesRepository
from .._models import (
    Service,
    ServiceFilter,
    ServiceLabelValue,
    ServiceOptionalField,
    ServiceSort,
    ServiceSortColumn,
    ServiceSortDirection,
    ServiceStateLabel,
    UnixTimestamp,
)
from .._repositories import HostServicesRepository
from ._family import MONITOR_SERVICES_FAMILY
from ._filters import (
    parse_as_livestatus_filter,
    scope_filter_by_site,
    SERVICE_FILTER_NODE,
    ServiceFilterNode,
)
from ._limits import (
    DEFAULT_SERVICE_LIMIT,
    MAX_SERVICE_LIMIT,
    MIN_SERVICE_LIMIT,
    resolve_service_limit,
)
from ._modes import build_service_modes_by_id, ServiceModeInfo
from ._perfometer import ServicePerfometer
from ._reschedule_offer import build_reschedule_offer, ServiceRescheduleOffer
from ._urls import service_view_link_by_id
from ._validators import parse_service_search_query, parse_service_sort_options

# Requesting no sorter is not the same as requesting no order: the repository reads an empty list
# as "the page default", which leads with Checkmk's own services.
_DEFAULT_SORT: tuple[ServiceSort, ...] = ()

# The page's default columns; everything else has to be asked for.
_DEFAULT_FIELDS: frozenset[ServiceOptionalField] = frozenset()


@api_model
class HostServiceEntry:
    name: str = api_field(description="Service name", example="Check_MK HW/SW Inventory")
    state: ServiceStateLabel = api_field(
        description=(
            "Service state. 'PENDING' means the service has never been checked, i.e. its state "
            "is still pending the first check result"
        ),
        example="OK",
    )
    is_flapping: bool = api_field(
        description="Whether the service state is flapping", example=False
    )
    stale: bool = api_field(
        description="Whether the service hasn't been checked recently enough", example=False
    )
    summary: str = api_field(
        description="Service summary",
        example="Found no data, execution time 0.0 sec",
    )
    last_check: UnixTimestamp | None = api_field(
        description=(
            "Unix timestamp of the service's last check. Null for services that have never been "
            "checked, i.e. those still pending their first check."
        ),
        example=1752405510,
    )
    last_state_change: UnixTimestamp | None = api_field(
        description=(
            "Unix timestamp of the service's last state change. Null for services that have "
            "never been checked, i.e. those still pending their first check."
        ),
        example=1752405540,
    )
    modes: list[ServiceModeInfo] | ApiOmitted = api_field(
        description=(
            "Active service modes (e.g. scheduled downtime, acknowledgement) rendered as linked "
            "icons. Empty when the service is in none of these modes."
        ),
        example=[],
        default_factory=ApiOmitted,
    )
    labels: dict[str, ServiceLabelValue] | ApiOmitted = api_field(
        description="Service labels, keyed by label name. Omitted when the service has none.",
        example={"cmk/check_plugin": ServiceLabelValue(value="cpu_load", source="discovered")},
        default_factory=ApiOmitted,
    )
    tags: dict[str, str] | ApiOmitted = api_field(
        description="Service tags, keyed by tag group. Omitted when the service has none.",
        example={"criticality": "prod"},
        default_factory=ApiOmitted,
    )
    contacts: list[str] | ApiOmitted = api_field(
        description="Contacts responsible for this service. Omitted when it has none.",
        example=["hh"],
        default_factory=ApiOmitted,
    )
    contact_groups: list[str] | ApiOmitted = api_field(
        description="Contact groups this service is in. Omitted when it is in none.",
        example=["all"],
        default_factory=ApiOmitted,
    )
    groups: list[str] | ApiOmitted = api_field(
        description="Service groups this service is in. Omitted when it is in none.",
        example=["databases"],
        default_factory=ApiOmitted,
    )
    perfometer: ServicePerfometer | ApiOmitted = api_field(
        description=(
            "Perf-O-Meter of the service's performance data. Omitted when the service reports no "
            "performance data or none of it matches a Perf-O-Meter definition."
        ),
        default_factory=ApiOmitted,
    )
    graphs_link: str | ApiOmitted = api_field(
        description=(
            "Link to the page with the graphs of this service. Omitted when the service has none, "
            "or when not asked for."
        ),
        example="view.py?view_name=service_graphs&site=local&host=web-server-01&service=CPU+load",
        default_factory=ApiOmitted,
    )
    custom_icons: list[CustomIcon] | ApiOmitted = api_field(
        description=(
            "Custom icons of this service: the icons without an action, and the actions shown in "
            "the row. Omitted when the service has none, or when not asked for."
        ),
        example=[],
        default_factory=ApiOmitted,
    )
    reschedule: ServiceRescheduleOffer | ApiOmitted = api_field(
        description=(
            "What rescheduling this service does. Omitted for users who may not reschedule."
        ),
        default_factory=ApiOmitted,
    )

    @classmethod
    def from_domain(cls, service: Service) -> Self:
        return cls._from_domain(service)

    @classmethod
    def _from_domain(cls, service: Service, **extra: str) -> Self:
        return cls(
            **extra,
            name=service.name,
            state=service.state_label,
            is_flapping=service.is_flapping,
            stale=service.stale,
            summary=service.summary,
            last_check=service.last_check,
            last_state_change=service.last_state_change,
            modes=build_service_modes_by_id(
                service, hostname=service.host_name, site_id=service.site_id
            )
            or ApiOmitted(),
            labels=service.labels if service.labels is not None else ApiOmitted(),
            tags=service.tags if service.tags is not None else ApiOmitted(),
            contacts=service.contacts if service.contacts is not None else ApiOmitted(),
            contact_groups=service.contact_groups
            if service.contact_groups is not None
            else ApiOmitted(),
            groups=service.groups if service.groups is not None else ApiOmitted(),
            perfometer=ServicePerfometer.from_perf_data(
                service.perf_data,
                service.check_command,
                host_name=service.host_name,
                service_name=service.name,
                registered_perfometers=registered_perfometers(),
            )
            or ApiOmitted(),
            graphs_link=service_view_link_by_id(
                "service_graphs",
                site_id=service.site_id,
                hostname=service.host_name,
                service_name=service.name,
            )
            if service.has_graphs
            else ApiOmitted(),
            custom_icons=(
                None
                if service.icon_source is None
                else list(
                    custom_icons(
                        "service",
                        site_id=service.site_id,
                        host_name=service.host_name,
                        service_name=service.name,
                        source=service.icon_source,
                    )
                )
            )
            or ApiOmitted(),
            reschedule=build_reschedule_offer(service) or ApiOmitted(),
        )


@api_model
class HostServicesPageMeta:
    hostname: str = api_field(description="Host name", example="web-server-01")
    site_id: str = api_field(description="Site ID", example="local")
    limit: int | None = api_field(description="Applied row limit.", example=1000)
    matched: int = api_field(description="Total matched services", example=42)
    total: int = api_field(description="Total number of services", example=1234)
    unreachable_sites: list[str] = api_field(
        description=(
            "Holds the host's site when it could not be reached. The services and counts are empty "
            "then."
        ),
        example=[],
    )
    unsupported_sites: list[str] = api_field(
        description=(
            "Holds the host's site when it runs an older version than the central site. It is "
            "not queried, so the services and counts are empty then."
        ),
        example=[],
    )


@api_model
class HostServicesResponse:
    services: list[HostServiceEntry] = api_field(description="Services for this query", example=[])
    meta: HostServicesPageMeta = api_field(description="Page metadata")


@api_model
class ServicesRequestBody:
    limit: Annotated[int, Interval(ge=MIN_SERVICE_LIMIT, le=MAX_SERVICE_LIMIT)] | None = api_field(
        description=(
            "Number of services to return. Pass null to remove the limit entirely; this requires "
            "the 'general.ignore_hard_limit' permission and otherwise falls back to the maximum "
            f"of {MAX_SERVICE_LIMIT}."
        ),
        example=DEFAULT_SERVICE_LIMIT,
        default=DEFAULT_SERVICE_LIMIT,
    )
    sort: Annotated[
        list[ServiceSort] | ApiOmitted,
        PlainValidator(func=parse_service_sort_options, json_schema_input_type=list[str]),
    ] = api_field(
        description=(
            "Sort options. Each value is 'column:direction', e.g. 'name:asc'. "
            f"Allowed columns: {ServiceSortColumn.options()}. "
            f"Allowed directions: {ServiceSortDirection.options()}. "
            "Multiple values define a multi-column sort applied in the given order; a column must "
            "not be repeated."
        ),
        example="name:asc",
        default_factory=ApiOmitted,
    )
    q: Annotated[
        str | ApiOmitted,
        PlainValidator(func=parse_service_search_query, json_schema_input_type=str),
    ] = api_field(
        description=(
            "Search text, matched against the service name, its summary, and every text field "
            "asked for through `fields` (labels, tags, contacts, contact_groups, groups). Omit or "
            "pass empty string to return all services."
        ),
        example="CPU",
        default_factory=ApiOmitted,
    )
    filter: ServiceFilterNode | ApiOmitted = api_field(
        description="Boolean filter expression tree. Omit to return all services.",
        default_factory=ApiOmitted,
    )
    fields: frozenset[ServiceOptionalField] | ApiOmitted = api_field(
        description=(
            f"Optional field names to include. Allowed values: {ServiceOptionalField.options()}. "
            "Each one costs a livestatus column per service, so only ask for the ones a visible "
            "column needs. Omit to return the default fields only."
        ),
        example=["labels"],
        default_factory=ApiOmitted,
    )


def list_services(
    hostname: Annotated[
        AnnotatedHostName,
        PathParam(description="Host name", example="web-server-01"),
    ],
    site_id: Annotated[
        Annotated[SiteId, TypedPlainValidator(str, SiteIdConverter.should_be_authorized)],
        QueryParam(description="An existing site id", example="local"),
    ],
    api_context: ApiContext,
    body: ServicesRequestBody = ServicesRequestBody(),
) -> HostServicesResponse:
    """List services of a host to be consumed by the host services monitoring page."""
    try:
        return HostServicesTable(api_context.config.sites).list(
            hostname=hostname,
            site_id=site_id,
            limit=resolve_service_limit(body.limit, api_context.user),
            query="" if isinstance(body.q, ApiOmitted) else body.q,
            sorters=_DEFAULT_SORT if isinstance(body.sort, ApiOmitted) else body.sort,
            filter_node=None if isinstance(body.filter, ApiOmitted) else body.filter,
            fields=_DEFAULT_FIELDS if isinstance(body.fields, ApiOmitted) else body.fields,
        )
    except HostNotFoundError as exc:
        raise ProblemException(
            status=HTTPStatus.NOT_FOUND,
            title="The requested host was not found",
            detail=str(exc),
        ) from None
    except InvalidServiceFilterError as exc:
        raise ProblemException(
            status=HTTPStatus.BAD_REQUEST, title="Invalid filter", detail=str(exc)
        ) from None


class HostServicesTable:
    def __init__(self, site_configs: SiteConfigurations) -> None:
        self._site_ids = frozenset(site_configs)

    @staticmethod
    def parse_filter(raw: str) -> ServiceFilterNode:
        try:
            return SERVICE_FILTER_NODE.validate_json(raw)
        except ValidationError as exc:
            raise InvalidServiceFilterError(str(exc)) from exc

    def list(
        self,
        *,
        hostname: str,
        site_id: SiteId,
        limit: int | None,
        query: str,
        sorters: Sequence[ServiceSort],
        filter_node: ServiceFilterNode | None,
        fields: Set[ServiceOptionalField],
    ) -> HostServicesResponse:
        if site_id not in self._site_ids:
            raise HostNotFoundError(
                f"The host {hostname!r} was not found: the site {site_id!r} does not exist"
            )
        if site_id in unsupported_sites(sites.states()):
            return HostServicesResponse(
                services=[],
                meta=HostServicesPageMeta(
                    hostname=hostname,
                    site_id=site_id,
                    limit=limit,
                    matched=0,
                    total=0,
                    unreachable_sites=[],
                    unsupported_sites=[site_id],
                ),
            )
        with sites.only_sites(site_id):
            return _handle_list_services(
                LiveStatusHostServicesRepository(connection=sites.live()),
                hostname=hostname,
                site_id=site_id,
                limit=limit,
                query=query,
                sorters=sorters,
                filters=(
                    ServiceFilter("")
                    if filter_node is None
                    else _parse_host_services_filter(filter_node)
                ),
                fields=fields,
            )


def _parse_host_services_filter(node: ServiceFilterNode) -> ServiceFilter:
    try:
        scoped = scope_filter_by_site(node)
    except ValueError as exc:
        raise InvalidServiceFilterError(str(exc)) from exc
    if scoped.sites is not None:
        raise InvalidServiceFilterError(
            "The services of a host take their site from the 'site_id' query parameter, "
            "so the filter must not contain a 'site_id' condition."
        )
    return parse_as_livestatus_filter(node)


def _handle_list_services(
    host_services_repo: HostServicesRepository,
    *,
    hostname: str,
    site_id: str,
    limit: int | None = DEFAULT_SERVICE_LIMIT,
    query: str = "",
    sorters: Sequence[ServiceSort] = _DEFAULT_SORT,
    filters: ServiceFilter = ServiceFilter(""),
    fields: Set[ServiceOptionalField] = _DEFAULT_FIELDS,
) -> HostServicesResponse:
    if (
        not host_services_repo.host_exists(hostname)
        and site_id not in host_services_repo.unavailable_sites()
    ):
        raise HostNotFoundError(f"The host {hostname!r} was not found on site {site_id!r}")

    services = host_services_repo.fetch(
        hostname, limit=limit, query=query, sorters=sorters, filters=filters, fields=fields
    )
    # A sort the core orders differently reads all matching services, cut here after sorting.
    if limit is not None:
        services = services[:limit]
    total_service_count = host_services_repo.count_total(hostname)
    if limit is None:
        matched_service_count = len(services)
    elif query or filters:
        matched_service_count = host_services_repo.count_matched(
            hostname, query=query, filters=filters, fields=fields
        )
    else:
        matched_service_count = total_service_count
    # Asked again after reading, as the site may fail during the reads. Only the host's site
    # counts: the connection's dead sites span the whole request.
    site_unreachable = site_id in host_services_repo.unreachable_sites()

    return HostServicesResponse(
        services=[HostServiceEntry.from_domain(service) for service in services],
        meta=HostServicesPageMeta(
            hostname=hostname,
            site_id=site_id,
            limit=limit,
            matched=matched_service_count,
            total=total_service_count,
            unreachable_sites=[site_id] if site_unreachable else [],
            unsupported_sites=[],
        ),
    )


ENDPOINT_LIST_HOST_SERVICES = VersionedEndpoint(
    metadata=EndpointMetadata(
        path="/monitor/hosts/{hostname}/services",
        link_relation="cmk/list",
        method="post",
    ),
    permissions=EndpointPermissions(
        # Declared for the permission tracker: inspected via user.may() during the request, but
        # none is required.
        required=permissions.Undocumented(
            permissions.AnyPerm(
                [
                    permissions.OkayToIgnorePerm("general.see_all"),
                    permissions.OkayToIgnorePerm("bi.see_all"),
                    permissions.OkayToIgnorePerm("mkeventd.seeall"),
                    permissions.OkayToIgnorePerm("general.ignore_hard_limit"),
                    permissions.OkayToIgnorePerm("general.see_crash_reports"),
                    permissions.OkayToIgnorePerm("action.reschedule"),
                    # Checked per custom icon of a row, for the rows that ask for theirs.
                    permissions.PrefixPerm("icons_and_actions"),
                ]
            )
        )
    ),
    doc=EndpointDoc(family=MONITOR_SERVICES_FAMILY.name),
    behavior=EndpointBehavior(skip_locking=True, update_config_generation=False),
    versions={APIVersion.INTERNAL: EndpointHandler(handler=list_services)},
)
