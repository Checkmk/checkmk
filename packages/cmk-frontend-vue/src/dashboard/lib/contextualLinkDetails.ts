/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { useOptionalFilterDefinitions } from 'cmk-ui-library/components/filter'
import usei18n from 'cmk-ui-library/lib/i18n'

import type { ContextualLinkEntry } from '@/dashboard/lib/contextualLinkUrl'
import { ROLLING_FROM, type TimeRangeVariables } from '@/graphing/GlobalTimePicker/timeRangeUrl'

const SHOWN_FILTERS = 2

const { _t, _tn } = usei18n()

/** The title of a filter by its id. Call it in a component's setup. */
export function useFilterTitle(): (filterId: string) => string {
  // A shared dashboard has no filter definitions, so the ids stand in for their titles.
  const definitions = useOptionalFilterDefinitions()
  return (filterId) => definitions.value?.[filterId]?.title ?? filterId
}

function timeRangeText({ from }: TimeRangeVariables): string {
  const rolling = ROLLING_FROM.exec(from)
  if (rolling === null) {
    return _t('Time range')
  }
  const seconds = Number(rolling[1])
  if (seconds < 60) {
    return _tn('Last %{n} second', 'Last %{n} seconds', seconds, { n: seconds })
  }
  if (seconds % 86400 === 0) {
    return _tn('Last %{n} day', 'Last %{n} days', seconds / 86400, { n: seconds / 86400 })
  }
  if (seconds % 3600 === 0) {
    return _tn('Last %{n} hour', 'Last %{n} hours', seconds / 3600, { n: seconds / 3600 })
  }
  const minutes = Math.round(seconds / 60)
  return _tn('Last %{n} minute', 'Last %{n} minutes', minutes, { n: minutes })
}

function filtersLine(
  entry: ContextualLinkEntry,
  filterTitle: (filterId: string) => string
): string[] {
  if (entry.filterIds.length === 0) {
    return []
  }
  const hidden = entry.filterIds.length - SHOWN_FILTERS
  const filters = [
    ...entry.filterIds.slice(0, SHOWN_FILTERS).map(filterTitle),
    ...(hidden > 0 ? [`+${hidden}`] : [])
  ]
  return [_t('With filters from this item: %{filters}', { filters: filters.join(', ') })]
}

function contextText(count: number, afterFilters: boolean): string {
  return afterFilters
    ? _tn('Plus %{n} dashboard & widget filter', 'Plus %{n} dashboard & widget filters', count, {
        n: count
      })
    : _tn('%{n} dashboard & widget filter', '%{n} dashboard & widget filters', count, { n: count })
}

function alongLine(entry: ContextualLinkEntry, afterFilters: boolean): string[] {
  const parts = [
    ...(entry.contextFilterCount > 0 ? [contextText(entry.contextFilterCount, afterFilters)] : []),
    ...(entry.timeRange === null ? [] : [timeRangeText(entry.timeRange)])
  ]
  return parts.length === 0 ? [] : [parts.join(' · ')]
}

/**
 * What a link passes on to its target, line by line: the filters of the clicked element, then
 * the dashboard & widget filters and the time range that travel along.
 */
export function contextualLinkDetails(
  entry: ContextualLinkEntry,
  filterTitle: (filterId: string) => string
): string[] {
  if (!entry.showsFiltersAndTimeRange) {
    return []
  }
  const filters = filtersLine(entry, filterTitle)
  return [...filters, ...alongLine(entry, filters.length > 0)]
}
