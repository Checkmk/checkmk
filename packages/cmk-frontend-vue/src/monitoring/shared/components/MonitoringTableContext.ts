/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { RowData, SortingState, Updater, VisibilityState } from '@tanstack/vue-table'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import type { ComputedRef, InjectionKey, Ref } from 'vue'

import type {
  ColumnCondition,
  MonitoringService
} from '@/monitoring/shared/services/MonitoringService'

import type { ColumnFilterDefinition } from './filter/types'

export type ColumnJustify = 'left' | 'center' | 'right'

declare module '@tanstack/vue-table' {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface ColumnMeta<TData extends RowData, TValue> {
    headerTitle?: TranslatedString
    /** Markup-capable help shown via CmkHelpText next to the header label. */
    headerHelp?: TranslatedString
    pickerLabel?: TranslatedString
    justify?: ColumnJustify
    filter?: ColumnFilterDefinition
    selectColumn?: boolean
    hidden?: boolean
    /**
     * The column is never narrower than its header needs to show its label in full, along with
     * its sort icon, even while it is not sorted by, and its filter button. Not for columns with
     * `headerHelp`.
     */
    fitHeader?: boolean
    /**
     * How much of the width left beyond the columns' minimums the column takes, relative to the
     * other columns: one with 3 grows three times as fast as one with the default 1. Positive.
     */
    grow?: number
    /**
     * How much wider than its minimum the column may grow, where the minimum includes the width
     * that `fitHeader` asks for. Takes precedence over `maxSize`.
     */
    maxGrowth?: number
    /** The stretch column absorbs all remaining width. Ignored by MonitoringTable. */
    stretch?: boolean
  }
}

const JUSTIFY_TO_FLEX: Readonly<Record<ColumnJustify, 'flex-start' | 'center' | 'flex-end'>> = {
  left: 'flex-start',
  center: 'center',
  right: 'flex-end'
}

export function justifyToFlex(justify: ColumnJustify): 'flex-start' | 'center' | 'flex-end' {
  return JUSTIFY_TO_FLEX[justify]
}

export function resolveUpdater<S>(updater: Updater<S>, current: S): S {
  return typeof updater === 'function' ? (updater as (old: S) => S)(current) : updater
}

export type BreakpointToken = 's' | 'm' | 'l' | 'xl'

const BREAKPOINT_TOKEN_PX: Readonly<Record<BreakpointToken, number>> = {
  s: 320,
  m: 560,
  l: 800,
  xl: 1100
}

export type BreakpointValue = BreakpointToken | number

export function resolveBreakpoint(value: BreakpointValue): number {
  return typeof value === 'number' ? value : BREAKPOINT_TOKEN_PX[value]
}
export type CellBreakpoints = Readonly<Record<string, BreakpointValue>>

export const MONITORING_SERVICE: InjectionKey<MonitoringService<unknown>> =
  Symbol('MonitoringService')

/** What a panel does once a value in it narrowed the listing: make way for the result. */
export const AFTER_NARROW: InjectionKey<() => void> = Symbol('AfterNarrow')

/**
 * Where a click on a value in a panel leads instead of narrowing the listing behind it:
 * the address of a page that lists the hosts matching the condition. Provided, it takes
 * precedence over MONITORING_SERVICE, the value becomes a link to that page and
 * AFTER_NARROW is not called, as nothing behind the panel changes.
 */
export const NARROW_TARGET: InjectionKey<(condition: ColumnCondition) => string> =
  Symbol('NarrowTarget')

/** Whether the cells show their whole text, their row growing to fit it, rather than clip it. */
export const WRAPS_TEXT: InjectionKey<Readonly<Ref<boolean>>> = Symbol('WrapsText')

export interface MonitoringTableState {
  readonly sortState: Ref<SortingState>
  readonly columnVisibility: Ref<VisibilityState>
  updateSort(sortState: SortingState): void
}

export const MONITORING_TABLE_STATE: InjectionKey<MonitoringTableState> =
  Symbol('MonitoringTableState')

/** The width, per column id, that each `fitHeader` column needs to show its label in full. */
export type HeaderFitWidths = Record<string, number>

/** The horizontal padding of a cell around its content. */
export const CELL_PADDING = 16

/** Spare width so a sub-pixel difference between canvas and DOM layout doesn't wrap a glyph. */
export const SUBPIXEL_SLACK = 1

export const TABLE_BORDER_SPACING = 1
export const TABLE_BORDER_SPACING_PX = `${TABLE_BORDER_SPACING}px`

export interface ColumnLayoutInfo {
  width: number | null
  /** The narrowest the column gets: its minSize, or its label's width if wider. */
  minWidth?: number | undefined
  pinnedLeft: number | null
  pinnedRight: number | null
  isLastPinned: boolean
  isFirstPinnedRight: boolean
  justify: ColumnJustify
}

export const COLUMN_LAYOUT_KEY: InjectionKey<ComputedRef<Map<string, ColumnLayoutInfo>>> = Symbol(
  'monitoringTableColumnLayout'
)

/** Drag handlers provided by EditableTable for row reordering, consumed by DragHandleCell. */
export interface RowDragHandlers {
  dragStart: (event: DragEvent) => void
  drag: (event: DragEvent) => void
  dragEnd: (event: DragEvent) => void
}

export const ROW_DRAG_KEY: InjectionKey<RowDragHandlers> = Symbol('editableTableRowDrag')
