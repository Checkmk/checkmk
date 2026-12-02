/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Aggregator } from 'cmk-shared-typing/typescript/aggregation'
import type { ConsolidationFunction as WireConsolidationFunction } from 'cmk-shared-typing/typescript/consolidation'
import type { paths } from 'cmk-shared-typing/typescript/openapi_internal'

import { ATTRIBUTE_KIND_ORDER as KIND_DISPLAY_ORDER } from '@/telemetry-metrics/attribute-kind'

import type { ServiceModel } from './types'

type CreateCustomServicePath = '/domain-types/custom_service/collections/all'
type CustomServicePath = '/objects/custom_service/{configuration_name}'

export type CustomServiceDefinition = NonNullable<
  paths[CreateCustomServicePath]['post']['requestBody']
>['content']['application/json']

/** The body of an update: the same definition, minus the name that identifies it. */
export type CustomServiceUpdate = NonNullable<
  paths[CustomServicePath]['put']['requestBody']
>['content']['application/json']

type TemplateAttributesPath = '/domain-types/custom_service/actions/template_attributes/invoke'

export type TemplateAttributesRequest = NonNullable<
  paths[TemplateAttributesPath]['post']['requestBody']
>['content']['application/json']

export type TemplateAttributes =
  paths[TemplateAttributesPath]['post']['responses'][200]['content']['application/json']

type ResolveHostNameTemplatePath =
  '/domain-types/custom_service/actions/resolve_host_name_template/invoke'

export type HostNameTemplateResolutionRequest = NonNullable<
  paths[ResolveHostNameTemplatePath]['post']['requestBody']
>['content']['application/json']

export type HostNameTemplateResolution =
  paths[ResolveHostNameTemplatePath]['post']['responses'][200]['content']['application/json']

type ResolveServicesPath = '/domain-types/custom_service/actions/resolve_services/invoke'

export type ServicesToCreateRequest = NonNullable<
  paths[ResolveServicesPath]['post']['requestBody']
>['content']['application/json']

export type ServicesToCreate =
  paths[ResolveServicesPath]['post']['responses'][200]['content']['application/json']

type OpenTelemetryDataPath = '/domain-types/custom_service/actions/opentelemetry_data/invoke'

export type HostOpenTelemetryData =
  paths[OpenTelemetryDataPath]['post']['responses'][200]['content']['application/json']['hosts'][number]

const MACRO_PREFIXES = {
  resource: 'RESOURCE_ATTR',
  scope: 'SCOPE_ATTR',
  data_point: 'DATA_POINT_ATTR'
} as const

export function templateMacro({ kind, key }: TemplateAttributes['attributes'][number]): string {
  return `$${MACRO_PREFIXES[kind]}.${key}$`
}

export type TemplateAttribute = TemplateAttributes['attributes'][number]

export interface TemplateAttributeGroup {
  kind: TemplateAttribute['kind']
  attributes: TemplateAttribute[]
}

/** The attributes whose key contains the query, by kind, leaving out kinds without any */
export function groupTemplateAttributes(
  attributes: TemplateAttribute[],
  query: string
): TemplateAttributeGroup[] {
  const needle = query.trim().toLowerCase()
  return KIND_DISPLAY_ORDER.map((kind) => ({
    kind,
    attributes: attributes.filter(
      (attribute) => attribute.kind === kind && attribute.key.toLowerCase().includes(needle)
    )
  })).filter((group) => group.attributes.length > 0)
}

export type CustomServiceExtensions =
  paths[CustomServicePath]['get']['responses'][200]['content']['application/json']['extensions']

/** A model the endpoint accepts: a metric and either a host or a host name template. */
export type CompleteModel = ServiceModel & { metricName: string } & (
    | { hostName: string; hostNameTemplate: null }
    | { hostName: null; hostNameTemplate: string }
  )

const SERIES_ATTRIBUTES_MACRO = '$SERIES_ATTRIBUTES$'

const SERIES_ATTRIBUTES_SUFFIX = ` ${SERIES_ATTRIBUTES_MACRO}`

// The order the check plugin appends the values of the kinds in
const ATTRIBUTE_KIND_ORDER = ['data_point', 'resource', 'scope'] as const

type AttributeKey = Aggregator['stages'][number]['aggregate_by'][number]

function preservedKeys(consolidation: WireConsolidationFunction): AttributeKey[] | null {
  switch (consolidation.function) {
    case 'histogram_preserve_quantile':
    case 'histogram_preserve_fraction_below':
    case 'histogram_preserve_fraction_between':
      return consolidation.group_by.map(({ kind, key }) => ({ kind, name: key }))
    default:
      return null
  }
}

// Mirrors grouped_attributes: only the keys every grouping step groups by survive, in the order
// the check plugin appends their values in. Null if the series are not grouped.
export function appendedAttributesOfGrouping(
  consolidation: WireConsolidationFunction,
  aggregator: Aggregator | undefined
): TemplateAttributes['attributes'] | null {
  let keys = preservedKeys(consolidation)
  for (const stage of aggregator?.stages ?? []) {
    const kept = keys
    keys =
      kept === null
        ? [...stage.aggregate_by]
        : stage.aggregate_by.filter((a) => kept.some((b) => a.kind === b.kind && a.name === b.name))
  }
  if (keys === null) {
    return null
  }
  return keys
    .sort(
      (a, b) =>
        ATTRIBUTE_KIND_ORDER.indexOf(a.kind) - ATTRIBUTE_KIND_ORDER.indexOf(b.kind) ||
        // By code unit like the check plugin, not locale-aware like localeCompare
        (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)
    )
    .map(({ kind, name }) => ({ kind, key: name }))
}

function serviceNameTemplate(model: ServiceModel): string {
  return model.appendSeriesAttributes
    ? `${model.serviceName.trim()}${SERIES_ATTRIBUTES_SUFFIX}`
    : model.serviceName
}

export type AggregationProblem = 'thresholds_missing' | 'thresholds_out_of_order'

export function aggregationProblem(
  consolidation: WireConsolidationFunction
): AggregationProblem | undefined {
  switch (consolidation.function) {
    case 'histogram_fraction_below':
    case 'histogram_preserve_fraction_below':
      return consolidation.threshold === undefined ? 'thresholds_missing' : undefined
    case 'histogram_fraction_between':
    case 'histogram_preserve_fraction_between': {
      const { lower_threshold: lower, upper_threshold: upper } = consolidation
      if (lower === undefined || upper === undefined) {
        return 'thresholds_missing'
      }
      return lower < upper ? undefined : 'thresholds_out_of_order'
    }
    default:
      return undefined
  }
}

function hostAssignment(model: CompleteModel): CustomServiceUpdate['host_assignment'] {
  return model.hostNameTemplate === null
    ? { mode: 'explicit_host', host_name: model.hostName }
    : { mode: 'host_name_template', host_name_template: model.hostNameTemplate }
}

function newHostFolderList(
  newHostFolders: Record<string, string>
): NonNullable<CustomServiceUpdate['new_host_folders']> {
  return Object.entries(newHostFolders).map(([hostName, folder]) => ({
    host_name: hostName,
    folder
  }))
}

function customServiceBody(
  model: CompleteModel,
  newHostFolders: Record<string, string>
): CustomServiceUpdate {
  return {
    host_assignment: hostAssignment(model),
    configuration: {
      metric_name: model.metricName,
      service_name_template: serviceNameTemplate(model),
      ...(model.attributeFilter === undefined ? {} : { attribute_filter: model.attributeFilter }),
      consolidation: model.consolidation,
      ...(model.aggregator === undefined ? {} : { aggregator: model.aggregator })
    },
    ...(Object.keys(newHostFolders).length === 0
      ? {}
      : { new_host_folders: newHostFolderList(newHostFolders) })
  }
}

export function buildCustomServiceDefinition(
  model: CompleteModel,
  newHostFolders: Record<string, string> = {}
): CustomServiceDefinition {
  return {
    configuration_name: model.configurationName,
    ...customServiceBody(model, newHostFolders)
  }
}

export function buildCustomServiceUpdate(
  model: CompleteModel,
  newHostFolders: Record<string, string> = {}
): CustomServiceUpdate {
  return customServiceBody(model, newHostFolders)
}

/** ``configurationName`` is the stored custom service being edited, if any. */
export function buildResolveServicesRequest(
  model: CompleteModel,
  configurationName: string | null,
  newHostFolders: Record<string, string> = {}
): ServicesToCreateRequest {
  return {
    ...customServiceBody(model, newHostFolders),
    ...(configurationName === null ? {} : { configuration_name: configurationName })
  }
}

export function serviceModelFrom(
  configurationName: string,
  extensions: CustomServiceExtensions
): ServiceModel {
  const { host_assignment: assignment, configuration } = extensions
  // Any other template is kept verbatim, so that saving it does not rename its services
  const template = configuration.service_name_template
  const appendSeriesAttributes = template.endsWith(SERIES_ATTRIBUTES_SUFFIX)
  return {
    configurationName,
    metricName: configuration.metric_name,
    metricTypes: [],
    attributeFilter: configuration.attribute_filter,
    consolidation: configuration.consolidation,
    aggregator: configuration.aggregator,
    serviceName: appendSeriesAttributes
      ? template.slice(0, -SERIES_ATTRIBUTES_SUFFIX.length)
      : template,
    appendSeriesAttributes,
    hostName: assignment.mode === 'explicit_host' ? assignment.host_name : null,
    hostNameTemplate:
      assignment.mode === 'host_name_template' ? assignment.host_name_template : null
  }
}
