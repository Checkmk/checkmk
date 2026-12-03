/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { ColumnDef, ColumnPinningState } from '@tanstack/vue-table'
import type { Site } from 'cmk-shared-typing/typescript/monitoring/all_services'
import usei18n from 'cmk-ui-library/lib/i18n'

import {
  type HostServicesColumnOptions,
  useHostServicesColumns
} from '@/monitoring/host-services/columns'
import type { HostState, ServiceEntry } from '@/monitoring/shared/api/types'
import type {
  CheckboxListFilter,
  StringInputWithCheckboxListFilter
} from '@/monitoring/shared/components/filter/types'
import { INDICATOR_COLUMN_ID } from '@/monitoring/shared/components/indicatorColumn'
import { ACTIONS_COLUMN_ID, LONG_TEXT_COLUMN_GROW } from '@/monitoring/shared/constants'
import { columnId } from '@/monitoring/shared/tableState/schema'

export interface AllServicesColumnOptions extends HostServicesColumnOptions {
  sites: readonly Site[]
}

const HIDDEN_BY_DEFAULT: ReadonlySet<string> = new Set<keyof ServiceEntry>([
  'last_state_change',
  'last_check',
  'perfometer'
])

/** The site only tells services apart when there is more than one. */
export function distinguishesSites(sites: readonly Site[]): boolean {
  return sites.length > 1
}

export function buildAllServicesColumnPinning({
  includeSelect
}: HostServicesColumnOptions): ColumnPinningState {
  return {
    left: [...(includeSelect ? ['select'] : []), 'state', 'name'],
    right: [ACTIONS_COLUMN_ID]
  }
}

export function useAllServicesColumns({
  sites,
  ...options
}: AllServicesColumnOptions): ColumnDef<ServiceEntry>[] {
  const { _t } = usei18n()

  const hostFilter: StringInputWithCheckboxListFilter<
    'host_name',
    'host_state',
    'host_in_downtime'
  > = {
    type: 'string-input-with-checkbox-list',
    field: 'host_name',
    checkboxField: 'host_state',
    options: [
      { value: 'UP', title: _t('UP') },
      { value: 'DOWN', title: _t('DOWN') },
      { value: 'UNREACHABLE', title: _t('UNREACH') },
      { value: 'PENDING', title: _t('PENDING') }
    ] satisfies { value: HostState; title: string }[],
    flags: [{ field: 'host_in_downtime', title: _t('Host in downtime') }]
  }

  const siteFilter: CheckboxListFilter<'site_id'> = {
    type: 'checkbox-list',
    field: 'site_id',
    options: sites.map((site) => ({ value: site.id, title: site.alias }))
  }

  const hostColumn: ColumnDef<ServiceEntry> = {
    accessorKey: 'host_name',
    header: _t('Host'),
    sortDescFirst: false,
    enableHiding: false,
    minSize: 120,
    maxSize: 300,
    meta: { filter: hostFilter, grow: LONG_TEXT_COLUMN_GROW }
  }

  const siteColumn: ColumnDef<ServiceEntry> = {
    accessorKey: 'site_id',
    header: _t('Site'),
    sortDescFirst: false,
    minSize: 100,
    maxSize: 300,
    meta: { filter: siteFilter, hidden: !distinguishesSites(sites), grow: LONG_TEXT_COLUMN_GROW }
  }

  const serviceColumns = useHostServicesColumns<ServiceEntry>(options).map((column) =>
    HIDDEN_BY_DEFAULT.has(columnId(column) ?? '')
      ? { ...column, meta: { ...column.meta, hidden: true } }
      : column
  )
  // The host and site follow the summary and its indicators.
  const indicatorIndex = serviceColumns.findIndex(
    (column) => columnId(column) === INDICATOR_COLUMN_ID
  )
  return [
    ...serviceColumns.slice(0, indicatorIndex + 1),
    hostColumn,
    siteColumn,
    ...serviceColumns.slice(indicatorIndex + 1)
  ]
}
