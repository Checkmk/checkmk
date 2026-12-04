<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts" generic="T">
import {
  type ColumnDef,
  type ColumnFiltersState,
  type ColumnPinningState,
  type Row,
  type RowSelectionState,
  getCoreRowModel,
  useVueTable
} from '@tanstack/vue-table'
import { useVirtualizer } from '@tanstack/vue-virtual'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import { BREAKPOINTS } from 'cmk-ui-library/lib/breakpoints'
import usei18n from 'cmk-ui-library/lib/i18n'
import { useResizeObserver } from 'cmk-ui-library/lib/useResizeObserver'
import { type ComponentPublicInstance, computed, inject, nextTick, provide, ref, watch } from 'vue'

import TableSkeleton from '@/loading-transition/TableSkeleton.vue'
import type { FetchState } from '@/monitoring/shared/services/MonitoringService'
import type { TextWrapping } from '@/monitoring/shared/types'

import {
  COLUMN_LAYOUT_KEY,
  type ColumnJustify,
  type ColumnLayoutInfo,
  type HeaderFitWidths,
  MONITORING_SERVICE,
  MONITORING_TABLE_STATE,
  TABLE_BORDER_SPACING,
  TABLE_BORDER_SPACING_PX,
  WRAPS_TEXT,
  resolveUpdater
} from './MonitoringTableContext'
import MonitoringTableHeader from './MonitoringTableHeader.vue'
import MonitoringTableRow from './MonitoringTableRow.vue'

const DEFAULT_COLUMN_MIN_SIZE = 20
const DEFAULT_COLUMN_MAX_SIZE = Number.POSITIVE_INFINITY
// Below breakpoint m (sizes s and xs) pinned columns would take up most of the width, so
// nothing is pinned and the whole table scrolls instead.
const MIN_PINNING_CONTAINER_WIDTH = BREAKPOINTS.m
const borderSpacing = TABLE_BORDER_SPACING_PX

const props = defineProps<{
  rows: T[]
  /** Opens the details of a row clicked anywhere outside its own click targets. */
  openRow?: ((row: T) => void) | undefined
  /**
   * The kind of fetch in flight: `'foreground'` (initial load or
   * search/filter/sort) shows the skeleton; `'background'` (refresh-timer poll)
   * refreshes silently; `'idle'` when nothing is in flight.
   */
  fetchState: FetchState
  hasLoaded?: boolean
  loadFailed?: boolean
  columns: ColumnDef<T>[]
  filterState: ColumnFiltersState
  getRowKey?: (row: T, index: number) => string | number
  columnPinning?: ColumnPinningState
  /** Clips a cell's text after three lines unless it is `'wrap'`. */
  textWrapping?: TextWrapping | undefined
}>()

const emit = defineEmits<{
  (event: 'update:filterState', value: ColumnFiltersState): void
  (event: 'retry'): void
}>()

const { _t } = usei18n()

const monitoringService = inject(MONITORING_SERVICE, null)
const tableState = inject(MONITORING_TABLE_STATE, null) ?? monitoringService
const showSkeleton = computed(() => !props.hasLoaded || props.fetchState === 'foreground')
const showEmptyState = computed(
  () => props.hasLoaded && props.rows.length === 0 && props.loadFailed !== true
)

const rowSelection = defineModel<RowSelectionState>('rowSelection', { default: () => ({}) })

// The select column is the switch: a caller that does not offer one - because the user may run no
// command on a selection - gets no selectable rows either, not even programmatically.
const selectionEnabled = computed(() =>
  props.columns.some((column) => column.meta?.selectColumn === true)
)

const table = useVueTable({
  // Server-side sort/filter — we bypass getRowModel() and slot rows directly.
  get data() {
    return props.rows
  },
  get columns() {
    return props.columns
  },
  state: {
    get sorting() {
      return tableState?.sortState.value ?? []
    },
    get columnFilters() {
      return props.filterState
    },
    get columnPinning() {
      return props.columnPinning ?? {}
    },
    get columnVisibility() {
      return tableState?.columnVisibility.value ?? {}
    },
    get rowSelection() {
      return rowSelection.value
    }
  },
  enableColumnPinning: true,
  get enableRowSelection() {
    return selectionEnabled.value
  },
  manualSorting: true,
  manualFiltering: true,
  // Filter values are opaque ColumnFilterNode objects resolved server-side, so
  // the fn is never run. It is set explicitly only to stop TanStack from
  // auto-detecting a per-column fn: a numeric column would otherwise get
  // `inNumberRange`, whose autoRemove discards our node objects (no [0]/[1]),
  // silently dropping numeric filters the moment they are applied.
  defaultColumn: {
    filterFn: () => true
  },
  // Key selection by the stable row key so it survives server-side reordering.
  ...(props.getRowKey
    ? { getRowId: (row: T, index: number) => String(props.getRowKey!(row, index)) }
    : {}),
  onSortingChange: (updater) => {
    tableState?.updateSort(resolveUpdater(updater, tableState.sortState.value))
  },
  onColumnFiltersChange: (updater) => {
    emit('update:filterState', resolveUpdater(updater, props.filterState))
  },
  onRowSelectionChange: (updater) => {
    rowSelection.value = resolveUpdater(updater, rowSelection.value)
  },
  getCoreRowModel: getCoreRowModel()
})

// --- Column pinning ------------------------------------------------------
const pinningEnabled = computed(
  () =>
    (props.columnPinning?.left?.length ?? 0) > 0 || (props.columnPinning?.right?.length ?? 0) > 0
)

const wrapperRef = ref<HTMLElement | null>(null)
const containerWidth = ref<number | null>(null)
const headerHeight = ref(0)

function measure(width: number): void {
  containerWidth.value = width
  const thead = wrapperRef.value?.querySelector('thead')
  if (thead) {
    headerHeight.value = thead.getBoundingClientRect().height
  }
}

const { observe } = useResizeObserver((entries) => {
  const entry = entries[0]
  if (entry) {
    measure(entry.contentRect.width)
  }
})
observe(wrapperRef)

// measure as soon as the wrapper mounts, before the observer's first async delivery.
watch(
  wrapperRef,
  (el) => {
    if (el) {
      measure(el.getBoundingClientRect().width)
    }
  },
  { immediate: true }
)

interface ColumnMetric {
  id: string
  min: number
  max: number
  grow: number
  isLeftPinned: boolean
  isRightPinned: boolean
  justify: ColumnJustify
}

// Reported by the header for the columns that must not cut their label.
const headerFitWidths = ref<HeaderFitWidths>({})

const columnMetrics = computed<ColumnMetric[]>(() =>
  table.getVisibleLeafColumns().map((column) => {
    const min = Math.max(
      column.columnDef.minSize ?? DEFAULT_COLUMN_MIN_SIZE,
      headerFitWidths.value[column.id] ?? 0
    )
    return {
      id: column.id,
      min,
      max:
        column.columnDef.meta?.maxGrowth === undefined
          ? Math.max(column.columnDef.maxSize ?? DEFAULT_COLUMN_MAX_SIZE, min)
          : min + column.columnDef.meta.maxGrowth,
      grow: column.columnDef.meta?.grow ?? 1,
      isLeftPinned: column.getIsPinned() === 'left',
      isRightPinned: column.getIsPinned() === 'right',
      justify: column.columnDef.meta?.justify ?? 'left'
    }
  })
)

const totalMinWidth = computed(() =>
  columnMetrics.value.reduce((sum, metric) => sum + metric.min, 0)
)

const borderSpacingTotal = computed(() => (columnMetrics.value.length + 1) * TABLE_BORDER_SPACING)

function distributeWidths(available: number, metrics: ColumnMetric[]): number[] {
  const columns = metrics.map((metric) => ({
    width: metric.min,
    max: metric.max,
    grow: metric.grow
  }))
  const totalMin = metrics.reduce((sum, metric) => sum + metric.min, 0)
  if (!Number.isFinite(available) || available <= totalMin) {
    return columns.map((column) => column.width)
  }
  const totalMax = metrics.reduce((sum, metric) => sum + metric.max, 0)
  const target = Math.min(available, totalMax)
  let remaining = target - totalMin
  let growable = columns.filter((column) => column.width < column.max)
  while (remaining > 0.5 && growable.length > 0) {
    const shared = remaining
    const totalGrow = growable.reduce((sum, column) => sum + column.grow, 0)
    let cappedAny = false
    for (const column of growable) {
      const grow = Math.min((shared * column.grow) / totalGrow, column.max - column.width)
      column.width += grow
      remaining -= grow
      if (column.width >= column.max) {
        cappedAny = true
      }
    }
    growable = growable.filter((column) => column.width < column.max)
    if (!cappedAny) {
      break
    }
  }

  const rounded = columns.map((column) => ({
    value: Math.floor(column.width),
    max: column.max,
    frac: column.width - Math.floor(column.width)
  }))
  let leftover = Math.floor(target) - rounded.reduce((sum, column) => sum + column.value, 0)
  for (const column of [...rounded].sort((a, b) => b.frac - a.frac)) {
    if (leftover <= 0) {
      break
    }
    if (column.value < column.max) {
      column.value += 1
      leftover -= 1
    }
  }
  return rounded.map((column) => column.value)
}

const pinningActive = computed(
  () =>
    pinningEnabled.value &&
    containerWidth.value !== null &&
    containerWidth.value >= MIN_PINNING_CONTAINER_WIDTH &&
    containerWidth.value - borderSpacingTotal.value < totalMinWidth.value
)

interface ColumnLayout {
  id: string
  index: number
  width: number
  min: number
  pinnedSide: 'left' | 'right' | null
  offset: number
  justify: ColumnJustify
}

const columnLayout = computed<ColumnLayout[]>(() => {
  const metrics = columnMetrics.value
  // Unmeasured (null) → treat as unconstrained so columns size to their min.
  const available =
    containerWidth.value === null
      ? Number.POSITIVE_INFINITY
      : containerWidth.value - borderSpacingTotal.value
  const widths = distributeWidths(available, metrics)
  const entries = metrics.map<ColumnLayout>((metric, index) => ({
    id: metric.id,
    index,
    width: widths[index] ?? metric.min,
    min: metric.min,
    pinnedSide: pinningActive.value
      ? metric.isLeftPinned
        ? 'left'
        : metric.isRightPinned
          ? 'right'
          : null
      : null,
    offset: 0,
    justify: metric.justify
  }))
  let leftOffset = TABLE_BORDER_SPACING
  for (const entry of entries) {
    if (entry.pinnedSide === 'left') {
      entry.offset = leftOffset
      leftOffset += entry.width + TABLE_BORDER_SPACING
    }
  }
  let rightOffset = TABLE_BORDER_SPACING
  for (let index = entries.length - 1; index >= 0; index--) {
    const entry = entries[index]!
    if (entry.pinnedSide === 'right') {
      entry.offset = rightOffset
      rightOffset += entry.width + TABLE_BORDER_SPACING
    }
  }
  return entries
})

const lastPinnedLeftIndex = computed(() =>
  columnLayout.value.reduce((last, entry) => (entry.pinnedSide === 'left' ? entry.index : last), -1)
)

const firstPinnedRightIndex = computed(() =>
  columnLayout.value.reduce(
    (first, entry) => (entry.pinnedSide === 'right' && first === -1 ? entry.index : first),
    -1
  )
)

const totalWidth = computed(() => columnLayout.value.reduce((sum, entry) => sum + entry.width, 0))

// Laid out once measured, pinned or not.
const layoutEnabled = computed(() => pinningEnabled.value || containerWidth.value !== null)

const tableWidth = computed(() => (layoutEnabled.value ? `${totalWidth.value}px` : '100%'))

// Columns that are all capped lay out narrower than the container. Without pinned columns the
// browser may widen them to fill it; pinned ones need the exact widths for their offsets.
const tableMinWidth = computed(() => (pinningEnabled.value ? 'auto' : '100%'))

const columnInfos = computed<Map<string, ColumnLayoutInfo>>(() => {
  const infos = new Map<string, ColumnLayoutInfo>()
  for (const entry of columnLayout.value) {
    infos.set(entry.id, {
      width: containerWidth.value === null ? null : entry.width,
      minWidth: entry.min,
      pinnedLeft: entry.pinnedSide === 'left' ? entry.offset : null,
      pinnedRight: entry.pinnedSide === 'right' ? entry.offset : null,
      isLastPinned: entry.index === lastPinnedLeftIndex.value,
      isFirstPinnedRight: entry.index === firstPinnedRightIndex.value,
      justify: entry.justify
    })
  }
  return infos
})
provide(COLUMN_LAYOUT_KEY, columnInfos)

const wrapsText = computed(() => props.textWrapping === 'wrap')
provide(WRAPS_TEXT, wrapsText)

const leafColumnCount = computed(() => columnMetrics.value.length)

function rowKeyOf(index: number): string | number {
  return props.getRowKey ? props.getRowKey(props.rows[index]!, index) : index
}

const rowVirtualizer = useVirtualizer(
  computed(() => ({
    count: props.rows.length,
    getScrollElement: () => wrapperRef.value,
    estimateSize: () => 33,
    overscan: 12,
    scrollMargin: headerHeight.value,
    getItemKey: rowKeyOf
  }))
)

// Heights measured under the other choice no longer hold for rows out of view.
watch(wrapsText, () => rowVirtualizer.value.measure())

// A row the page asked to reveal - a detail panel restored from the URL, whose
// row may be far down the listing. Waits a tick so the virtualizer has measured
// the rows it was handed, and clears the request either way: a row the listing
// does not carry cannot be scrolled to, and retrying later would yank the
// viewport around long after the fact.
watch(
  () => monitoringService?.rowToReveal.value ?? null,
  async (row) => {
    if (row === null || monitoringService === null) {
      return
    }
    const index = props.rows.findIndex((candidate) => (candidate as unknown) === row)
    await nextTick()
    if (index !== -1) {
      rowVirtualizer.value.scrollToIndex(index, { align: 'center' })
    }
    monitoringService.rowToReveal.value = null
  }
)

const virtualRows = computed(() => rowVirtualizer.value.getVirtualItems())
const totalSize = computed(() => rowVirtualizer.value.getTotalSize())

const paddingTop = computed(() => {
  const first = virtualRows.value[0]
  return first ? Math.max(0, first.start - headerHeight.value) : 0
})
const paddingBottom = computed(() => {
  const last = virtualRows.value[virtualRows.value.length - 1]
  return last ? Math.max(0, totalSize.value - last.end + headerHeight.value) : 0
})

function measureRowElement(row: Element | ComponentPublicInstance | null): void {
  const element: unknown = row instanceof Element ? row : row?.$el
  if (element instanceof HTMLElement) {
    rowVirtualizer.value.measureElement(element)
  }
}

function rowAt(index: number): T {
  return props.rows[index]!
}

// getCoreRowModel keeps rows in data order (manual sort/filter), so the row
// model index lines up with the virtualized data index.
function tableRowAt(index: number): Row<T> {
  return table.getRowModel().rows[index]!
}
</script>

<template>
  <div
    ref="wrapperRef"
    class="monitoring-table"
    :class="{ 'monitoring-table--wrap': wrapsText }"
    :aria-busy="fetchState !== 'idle'"
  >
    <CmkAlert
      v-if="loadFailed"
      class="monitoring-table__load-error"
      variant="error"
      :heading="_t('Could not load the results')"
      :main-button="{ title: _t('Retry'), onclick: () => emit('retry') }"
      :text="_t('Check whether the site is reachable, then retry.')"
    />
    <TableSkeleton v-if="showSkeleton"></TableSkeleton>
    <table
      v-else
      class="monitoring-table__table"
      :style="{ width: tableWidth, minWidth: tableMinWidth }"
    >
      <colgroup v-if="layoutEnabled">
        <col v-for="entry in columnLayout" :key="entry.id" :style="{ width: `${entry.width}px` }" />
      </colgroup>
      <MonitoringTableHeader
        :header-groups="table.getHeaderGroups()"
        :disabled="showEmptyState"
        @fit-widths="headerFitWidths = $event"
      />
      <tbody>
        <tr v-if="showEmptyState">
          <td :colspan="columnLayout.length" class="monitoring-table__empty-cell">
            <slot name="empty-state" />
          </td>
        </tr>
        <template v-else>
          <tr v-if="paddingTop > 0" class="monitoring-table__spacer" aria-hidden="true">
            <td :colspan="leafColumnCount" :style="{ height: `${paddingTop}px` }"></td>
          </tr>
          <MonitoringTableRow
            v-for="virtualRow in virtualRows"
            :key="rowKeyOf(virtualRow.index)"
            :ref="measureRowElement"
            class="monitoring-table__row"
            :data-index="virtualRow.index"
            :clickable="openRow !== undefined"
            @open="openRow?.(rowAt(virtualRow.index))"
          >
            <slot
              name="row"
              :row="rowAt(virtualRow.index)"
              :table-row="tableRowAt(virtualRow.index)"
              :index="virtualRow.index"
            />
          </MonitoringTableRow>
          <tr v-if="paddingBottom > 0" class="monitoring-table__spacer" aria-hidden="true">
            <td :colspan="leafColumnCount" :style="{ height: `${paddingBottom}px` }"></td>
          </tr>
        </template>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.monitoring-table {
  width: 100%;
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
}

/* Read by the text cells, which clip after three lines where it is unset. */
.monitoring-table--wrap {
  --monitoring-table-line-clamp: none;
}

.monitoring-table__load-error {
  margin: 0 0 var(--dimension-4);
}

.monitoring-table__table {
  table-layout: fixed;
  border-collapse: separate;
  border-spacing: v-bind(borderSpacing);
  background: var(--ux-theme-4);
}

.monitoring-table__spacer {
  background: transparent;
}

.monitoring-table__spacer td {
  padding: 0;
  border: 0;
}
</style>
