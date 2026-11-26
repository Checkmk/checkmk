/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { CmkTimeSeriesGraph, Size } from 'cmk-shared-typing/typescript/cmk_time_series_graph'
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'

import type { BinUnit } from '../../utils/bins'
import type { ConsolidationFn } from '../consolidation'
import type { ZoomMode } from './interaction/selection'

export type {
  GraphOptions,
  MinimalRange,
  Size,
  UnitFormat,
  XAxis,
  YAxis
} from 'cmk-shared-typing/typescript/cmk_time_series_graph'

// The visible data (metrics, horizontal lines, resampled range) is produced by the graph data-fetch
// REST API, not the data-less render shell, so these mirror that endpoint's response models.
export type Metric = components['schemas']['ApiMetric']
export type MetricMetadata = components['schemas']['ApiMetricMetadata']
export type MetricRender = Metric['render']
export type LineRender = components['schemas']['ApiLineRender']
export type AreaRender = components['schemas']['ApiAreaRender']
export type BarRender = components['schemas']['ApiBarRender']
export type HorizontalLine = components['schemas']['ApiHorizontalLine']
export type ShadedRegion = components['schemas']['ApiShadedRegion']
export type TimeRange = components['schemas']['ApiTimeRange']

export type { BinUnit }

export type LineInterpolator = 'linear' | 'monotoneX' | 'basis'
export type SizeMode = Size['mode']

export type { ZoomMode }

export interface ValueRange {
  min: number
  max: number
}

export interface RequestedTimeRange {
  start: number
  end: number
}

export interface ZoomPayload {
  timeRange: TimeRange
  valueRange?: ValueRange
}

export interface PinPayload {
  time: number
}

export interface PendingTimeRange {
  timeRange: RequestedTimeRange
  kind: 'zoom' | 'pan'
}

export interface TimeSeriesGraphProps extends Pick<CmkTimeSeriesGraph, 'size' | 'options'> {
  view_time_range: TimeRange
  data_time_range?: TimeRange | undefined
  metrics: Metric[]
  horizontal_lines: HorizontalLine[]
  shaded_regions: ShadedRegion[]
  /** Widens the automatic value range so that every horizontal line is on the plot. */
  fitHorizontalLines?: boolean
  consolidationFunction?: ConsolidationFn
  curveInterpolator?: LineInterpolator
  /** The unit bar metrics are binned by; null while the graph holds no bar metric. */
  binUnit: BinUnit | null
  valueRange: ValueRange | null
  zoomMode: ZoomMode
  minTimeRange: number | null
  minValueRange: number | null
  atMinTimeZoom?: boolean
  showTimeAxis?: boolean
  showValueAxis?: boolean
  minValueAxisWidth?: number | undefined
  inspecting: boolean
  resetIconOnly?: boolean
  panEnabled: boolean
  zoomEnabled: boolean
  pinEnabled?: boolean
  highlightedMetricNames: string[]
  pinTime?: number | null
  pendingTimeRange?: PendingTimeRange | null
  /** Is needed for scatterplot tooltips, where we render the metric title as a caption. */
  metricTitle?: string | null | undefined
}
