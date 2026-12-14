/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { DashboardKey } from '@/dashboard/types/dashboard'
import type {
  FilterResult,
  LinkProperties,
  ResolvedLink,
  StatsLinkPart,
  VisualContext
} from '@/dashboard/types/widget'
import {
  type TimeRangeVariables,
  setTimeRangeVariables
} from '@/graphing/GlobalTimePicker/timeRangeUrl'
import { DRILLED_FROM_PARAM } from '@/page-header/drillUp'

const PAGE_BY_LOCATION_TYPE: Record<ResolvedLink['location']['type'], [string, string]> = {
  views: ['view.py', 'view_name'],
  dashboards: ['dashboard.py', 'name']
}

/** Marks a dashboard's link to a view, which may then open a new monitoring page instead. */
const DASHBOARD_LINK_PARAM = '_dashboard_link'

/** The URL of a resolved link for one element, with the effective context underneath. */
export function contextualLinkUrl(
  link: ResolvedLink,
  properties: Record<string, FilterResult>,
  effectiveContext: VisualContext,
  timeRange: TimeRangeVariables | null,
  drilledFrom: string | null
): string {
  const [page, nameVariable] = PAGE_BY_LOCATION_TYPE[link.location.type]
  const filters: VisualContext = {
    ...(link.include_context ? effectiveContext : {}),
    ...Object.fromEntries(
      Object.entries(properties).flatMap(([filterId, result]) =>
        result.status === 'encoded' ? [[filterId, result.variables]] : []
      )
    )
  }
  const params = new URLSearchParams({ [nameVariable]: link.location.name })
  for (const variables of Object.values(filters)) {
    for (const [variable, value] of Object.entries(variables)) {
      params.set(variable, value)
    }
  }
  if (link.include_time_range && timeRange !== null) {
    setTimeRangeVariables(params, timeRange)
  }
  params.set('filled_in', 'filter')
  params.set('_show_filter_form', link.show_filter_form ? '1' : '0')
  const dropped = Object.entries(properties).flatMap(([filterId, result]) => {
    // A key the clicked element lacks drops alone, while the filter carries the others.
    if (result.status === 'encoded') {
      return (result.missing_keys ?? []).map((key) => `${filterId}:no_such_key:${key}`)
    }
    // A filter the context carries in place of the clicked element's value still travels.
    if (filterId in filters) {
      return []
    }
    // A deferred filter the click could not value.
    if (result.status === 'deferred') {
      return [`${filterId}:no_value`]
    }
    const missingKeys = result.missing_keys ?? []
    return missingKeys.length > 0
      ? missingKeys.map((key) => `${filterId}:${result.reason}:${key}`)
      : [`${filterId}:${result.reason}`]
  })
  if (dropped.length > 0) {
    params.set('_dropped_filters', dropped.join(','))
  }
  if (drilledFrom) {
    params.set(DRILLED_FROM_PARAM, drilledFrom)
  }
  if (link.location.type === 'views') {
    params.set(DASHBOARD_LINK_PARAM, '1')
  }
  return `${page}?${params.toString()}`
}

export interface ContextualLinkEntry {
  /** The title of the target page. */
  title: string
  /** How the target relates to the clicked element. */
  description?: string | undefined
  href: string
  /** The filters the clicked element passes on, by id. */
  filterIds: string[]
  /** How many dashboard & widget filters travel along besides the element's own. */
  contextFilterCount: number
  /** The time range the link carries, as its URL variables. */
  timeRange: TimeRangeVariables | null
  /** Whether its menu row lists the filters and the time range, besides the target. */
  showsFiltersAndTimeRange: boolean
}

/** A link of a widget element that does not come from a resolved link, such as a built-in one. */
export function plainLinkEntry(title: string, href: string): ContextualLinkEntry {
  return {
    title,
    href,
    filterIds: [],
    contextFilterCount: 0,
    timeRange: null,
    showsFiltersAndTimeRange: false
  }
}

function hasValue(variables: Record<string, string>): boolean {
  return Object.values(variables).some((value) => value !== '')
}

/** How many filters of the context have a value, besides the given ones. */
export function countContextFilters(context: VisualContext, filterIds: string[]): number {
  return Object.entries(context).filter(
    ([filterId, variables]) => !filterIds.includes(filterId) && hasValue(variables)
  ).length
}

function describedEntry(
  link: ResolvedLink,
  properties: Record<string, FilterResult>,
  effectiveContext: VisualContext,
  timeRange: TimeRangeVariables | null,
  { href, valuesDeferred }: { href: string; valuesDeferred: boolean }
): ContextualLinkEntry {
  const filterIds = Object.entries(properties).flatMap(([filterId, result]) =>
    result.status === 'encoded' || (result.status === 'deferred' && valuesDeferred)
      ? [filterId]
      : []
  )
  const contextFilterCount = link.include_context
    ? countContextFilters(effectiveContext, filterIds)
    : 0
  return {
    title: link.title,
    description: link.description,
    href,
    filterIds,
    contextFilterCount,
    timeRange: link.include_time_range ? timeRange : null,
    showsFiltersAndTimeRange: link.show_filters_and_time_range
  }
}

/** How many links of an element lead anywhere, as `contextualLinkEntries` lists them. */
export function contextualLinkCount(links: ResolvedLink[], linkProperties: LinkProperties): number {
  return links.filter((_link, index) => linkProperties.links[index] !== undefined).length
}

/**
 * Each link of an element with its URL, in the order the widget offers them. A link with a
 * deferred filter leads to `deferredHref`, which values that filter before it opens the link.
 */
export function contextualLinkEntries(
  links: ResolvedLink[],
  linkProperties: LinkProperties,
  effectiveContext: VisualContext,
  timeRange: TimeRangeVariables | null,
  drilledFrom: string | null,
  deferredHref?: ((linkIndex: number) => string) | undefined
): ContextualLinkEntry[] {
  return links.flatMap((link, index) => {
    const properties = linkProperties.links[index]
    if (properties === undefined) {
      return []
    }
    const deferred = Object.values(properties).some((result) => result.status === 'deferred')
    const valuesDeferred = deferred && deferredHref !== undefined
    const href =
      deferred && deferredHref
        ? deferredHref(index)
        : contextualLinkUrl(link, properties, effectiveContext, timeRange, drilledFrom)
    return [describedEntry(link, properties, effectiveContext, timeRange, { href, valuesDeferred })]
  })
}

/**
 * The page that opens a statistics widget's link from its part or its total, after it valued
 * the link's deferred filters from the objects the click stands for.
 */
export function statsLinkUrl(
  dashboardKey: DashboardKey,
  widgetId: string,
  part: StatsLinkPart,
  linkIndex: number,
  effectiveContext: VisualContext,
  timeRange: TimeRangeVariables | null,
  drilledFrom: string | null
): string {
  const params = new URLSearchParams({
    dashboard_name: dashboardKey.name,
    dashboard_owner: dashboardKey.owner,
    widget_id: widgetId,
    part,
    link_index: String(linkIndex),
    context: JSON.stringify(effectiveContext)
  })
  if (timeRange !== null) {
    setTimeRangeVariables(params, timeRange)
  }
  if (drilledFrom) {
    params.set(DRILLED_FROM_PARAM, drilledFrom)
  }
  return `dashboard_stats_link.py?${params.toString()}`
}
