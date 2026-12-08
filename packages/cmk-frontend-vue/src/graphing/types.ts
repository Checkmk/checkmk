/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { AddTo, Interaction, YAxis } from 'cmk-shared-typing/typescript/cmk_time_series_graph'
import type { IconNames } from 'cmk-shared-typing/typescript/icon'

import type {
  BinUnit,
  HorizontalLine,
  Metric,
  ShadedRegion,
  TimeRange,
  ValueRange
} from './components/TimeSeriesGraph'
import type { ConsolidationFn } from './components/consolidation'

export type { HorizontalLine, Metric, ShadedRegion, TimeRange }

export interface TimeInterval {
  start: number // unix seconds
  end: number // unix seconds
}

// What the user has chosen (drives GraphDateTimeRangePicker).
// Distinct from TimeRange, which is what the RRD actually returned.
export type RequestedTimeRange = TimeInterval

export interface TimestampedRequest extends RequestedTimeRange {
  requestedAt: number // unix seconds
}

export interface FetchAnswer {
  dataTimeRange: TimeRange
  // Not recoverable from `dataTimeRange`: the fetch widens the window by its edge neighbours and
  // the backend answers on its own storage grid.
  request: TimestampedRequest
}

export interface SampleIndexRange {
  firstIndex: number
  lastIndex: number
}

/** The pin a legend shows a column for: its time and the index of the sample that covers it. */
export interface PinnedSample {
  time: number
  index: number
}

// Whether a committed range was translated (same span, shifted in time) or changed its
// span. The brush snapshot keeps the overview strip fixed under translation and
// re-derives it (multiplier × span) once the span changed.
export type TimeRangeCommitKind = 'translated_timerange' | 'changed_timerange_span'

// Who moved a fetch owner's requested time range: one of its own panels (by key), the page's
// time picker, or a different graph group on the page. A panel reacts by source instead of
// guessing whether a change was its own commit echoing back.
export type PanelKey = number
export type RangeChangeSource = 'time_picker' | 'other_group' | PanelKey
export interface RangeChange {
  version: number
  source: RangeChangeSource
}

/**
 * The bar's geometry is `window` projected through `drawnDomain`, so a window measured against a
 * strip it was never derived from lands anywhere. Only `useBrushSnapshot` assembles one, and it
 * writes both in a single assignment for that reason.
 */
export interface BrushSnapshot<TData> {
  drawnDomain: TimeInterval
  window: TimeInterval
  data: TData
}

export interface BrushOverview {
  metrics: Metric[]
  dataTimeRange: TimeRange
}

// The graph a burger-menu action acts on: the add-to backends store the specification and replay
// it, the export builds the request the legacy popup builds - out of the specification and the
// range the graph currently shows.
export interface BurgerMenuGraph {
  specification: Record<string, unknown>
  // The built graph, for the targets that store what a graph is made of instead of replaying how it
  // was requested.
  internal: string
  timeStart: number
  timeEnd: number
  consolidationFunction: ConsolidationFn
  // The Y axis range the user zoomed into, if any. Absent when the axis is auto-inferred.
  valueRange?: ValueRange | undefined
}

export type BurgerMenuCallable = (graph: BurgerMenuGraph) => Promise<void>
interface BurgerMenuAction {
  label: string
  ariaLabel: string
  icon?: IconNames
  onClick: BurgerMenuCallable
}
export interface BurgerMenuGroup {
  heading: string
  actions: BurgerMenuAction[]
}

// What a graph group applies to every graph it renders. The backend omits `display`
// entirely or sends the whole object, so a missing key is a bug, not "use the default".
export interface GraphDisplayOptions {
  show_consolidation: boolean
  show_legend: boolean
  show_title: boolean
  show_vertical_axis: boolean
  show_time_axis: boolean
  // In CSS pixels; the one field the backend may omit, leaving the renderer's default.
  min_value_axis_width?: number
}

// The presentational panel around the renderer with header, legend, and brush zones;
// the hosting group owns the data fetch and range state.
export interface GraphPanelProps {
  metrics: Metric[]
  /** The unit the bar metrics are binned by; absent while the graph holds no bar metric. */
  binUnit?: BinUnit | undefined
  answer: FetchAnswer | null
  requestedTimeRange: RequestedTimeRange
  // The requested range whose fetch failed, until the next fetch goes out.
  failedTimeRange?: RequestedTimeRange | undefined
  // Identifies this panel as the source of its own range commits.
  panelKey: PanelKey
  // The latest change to requestedTimeRange and who made it; absent until the first one.
  rangeChange?: RangeChange | undefined
  yAxis?: YAxis | null
  interaction: Interaction
  title?: string
  showTitle?: boolean
  showTimestamp?: boolean
  showTimeAxis?: boolean
  showValueAxis?: boolean
  minValueAxisWidth?: number | undefined
  horizontalLines?: HorizontalLine[]
  shadedRegions?: ShadedRegion[]
  /** Widens the automatic value range so that every shown horizontal line is on the plot. */
  fitHorizontalLines?: boolean
  // Outer figure dimensions (plot area + axis/label margins). The renderer derives
  // the plot (canvas) size by subtracting its margins.
  figureWidth: number
  figureHeight?: number
  showConsolidation?: boolean
  showLegend?: boolean
  legendPosition?: 'bottom' | 'right'
  brushSnapshot?: BrushSnapshot<BrushOverview> | undefined
  addTo?: AddTo | null | undefined
  isHoverGraph?: boolean
}

// `update:consolidationFn` is absent by necessity: `defineModel` already declares it in the panel.
export type GraphPanelEmits = {
  'update:requestedTimeRange': [value: RequestedTimeRange, kind: TimeRangeCommitKind]
  /** The smallest gap between the value-axis labels the graph currently draws. */
  'update:valueResolution': [value: number | null]
  'update:drawnSamples': [value: SampleIndexRange | null]
  'update:pinnedSample': [value: PinnedSample | null]
  inspect: []
}
