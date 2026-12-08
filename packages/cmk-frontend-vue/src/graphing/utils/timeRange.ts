/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { TimeRange } from '../components/TimeSeriesGraph'
import { indexOfValueCovering } from '../components/TimeSeriesGraph/axes/timeAxis'
import { MIN_ZOOM_SAMPLES, MIN_ZOOM_TIME_RANGE_SECONDS } from '../components/constants'
import type {
  PinnedSample,
  RequestedTimeRange,
  SampleIndexRange,
  TimeInterval,
  TimeRangeCommitKind,
  TimestampedRequest
} from '../types'
import {
  BIN_UNIT_SECONDS,
  type BinUnit,
  binEdges,
  binStart,
  foldedSampleIndices,
  gridStep
} from './bins'

export function sameRequestedTimeRange(a: RequestedTimeRange, b: RequestedTimeRange): boolean {
  return a.start === b.start && a.end === b.end
}

function snapDownToGrid(time: number, step: number): number {
  return Math.floor(time / step) * step
}

function hasUsableStep(range: TimeRange): boolean {
  return Number.isFinite(range.step) && range.step > 0
}

export function nowInSeconds(): number {
  return Math.floor(Date.now() / 1000)
}

// RRD writes a sample at the first check after its interval; checks run once a minute by default.
const SAMPLE_WRITE_DELAY_SECONDS = 60

function drawnEnd(requested: TimestampedRequest, served: TimeRange): number {
  const endsInTheFuture = requested.end > requested.requestedAt
  const newestWrittenSampleTime = snapDownToGrid(
    requested.requestedAt - SAMPLE_WRITE_DELAY_SECONDS,
    served.step
  )
  const end = endsInTheFuture
    ? snapDownToGrid(requested.end, served.step)
    : Math.min(requested.end, newestWrittenSampleTime)
  const keepsTheZoomFloor = end - requested.start >= minZoomSpan(served)
  return Math.min(keepsTheZoomFloor ? end : requested.end, served.end)
}

export function drawnTimeRange(requested: TimestampedRequest, served: TimeRange): TimeRange {
  const end = hasUsableStep(served) ? drawnEnd(requested, served) : requested.end
  const collapsesTheWindow = end <= requested.start
  return {
    start: requested.start,
    end: collapsesTheWindow ? requested.end : end,
    step: served.step
  }
}

function samplesCovering(drawn: TimeInterval, served: TimeRange): SampleIndexRange | null {
  if (!hasUsableStep(served)) {
    return null
  }
  return {
    firstIndex: Math.max(0, indexOfValueCovering(served, drawn.start)),
    lastIndex: indexOfValueCovering(served, drawn.end)
  }
}

/** Whether a pin at `pinTime` stands on the drawn window, edges included. */
export function pinInView(pinTime: number | null, drawn: TimeInterval): pinTime is number {
  return pinTime !== null && pinTime >= drawn.start && pinTime <= drawn.end
}

/** The sample a pin reads, or null while the pin is off the drawn window. */
export function pinnedSampleIn(
  pinTime: number | null,
  drawn: TimeInterval,
  served: TimeRange
): PinnedSample | null {
  if (!pinInView(pinTime, drawn) || !hasUsableStep(served)) {
    return null
  }
  return { time: pinTime, index: indexOfValueCovering(served, pinTime) }
}

// A fetch is answered at its RRA's resolution, coarser the further back it reaches; fewer than
// MIN_ZOOM_SAMPLES of those is too narrow to label. Without a step the configured minimum stands.
function minZoomSpan(served: TimeRange | undefined): number {
  if (served === undefined || !hasUsableStep(served)) {
    return MIN_ZOOM_TIME_RANGE_SECONDS
  }
  return Math.max(MIN_ZOOM_TIME_RANGE_SECONDS, MIN_ZOOM_SAMPLES * served.step)
}

// The renderer decimates to one M4 bucket per plotted column (TimeSeriesGraph.vue) and draws into a
// DPR-scaled bitmap, so a single sample per column collapses each bucket's min/max and loses the
// detail between samples. Requesting several samples per column keeps that detail. RRD serves this
// for free — RRDConsolidate never returns finer than the RRA step — while query backends honour the
// step literally, bounding a request at ~4x the plotted width in points.
const SAMPLES_PER_PLOTTED_COLUMN = 4

function computeStep(start: number, end: number, canvasWidth: number): number {
  return Math.max(60, Math.ceil((end - start) / (canvasWidth * SAMPLES_PER_PLOTTED_COLUMN)))
}

/** Plans the window to fetch for the requested range at the plotted width. */
export type FetchWindowPlanner = (range: RequestedTimeRange, canvasWidth: number) => TimeRange

/** Spans the requested range at a step that gives each plotted column several samples. */
export const planFetchWindowByWidth: FetchWindowPlanner = (range, canvasWidth) => ({
  start: range.start,
  end: range.end,
  step: computeStep(range.start, range.end, canvasWidth)
})

/** The requested range a zoom or pan commits: a pan keeps the asked span. */
export function committedTimeRange(
  asked: RequestedTimeRange,
  committed: RequestedTimeRange,
  kind: TimeRangeCommitKind
): RequestedTimeRange {
  // The drawn window differs from the asked one; adopting its span would change it on every pan.
  const end =
    kind === 'translated_timerange' ? committed.start + (asked.end - asked.start) : committed.end
  return { start: committed.start, end }
}

/** How a graph plans its fetch and draws its window along the time axis. */
export interface TimeAxis {
  /** The unit the renderer bins bar metrics by; null while the axis draws no bars. */
  binUnit: BinUnit | null
  planFetchWindow: FetchWindowPlanner
  drawnTimeRange(requested: TimestampedRequest, served: TimeRange): TimeRange
  /** The samples a drawn window shows; null when the served step cannot place them. */
  drawnSamples(drawn: TimeInterval, served: TimeRange): SampleIndexRange | null
  /** The shortest span a time zoom may reach, given the host's own minimum and the data on screen. */
  minSpan(hostMinimum: number | null, served: TimeRange | undefined): number | null
  /** The span at which a time zoom is refused, given the data on screen. */
  zoomFloor(served: TimeRange | undefined): number
}

/** A time axis that draws the samples where they lie. */
export function continuousTimeAxis(): TimeAxis {
  return {
    binUnit: null,
    planFetchWindow: planFetchWindowByWidth,
    drawnTimeRange,
    drawnSamples: samplesCovering,
    minSpan: (hostMinimum) => hostMinimum,
    zoomFloor: (served) => minZoomSpan(served)
  }
}

/**
 * A time axis that folds bar metrics into local-time bins. It fetches whole bins on the step that
 * meets their edges, so a resize does not fetch again. It draws from the bin that holds the
 * requested start to the requested end, whatever grid serves the bins: the outer bars hold their
 * whole bins, also where the window cuts them.
 */
export function binnedTimeAxis(binUnit: BinUnit, timeZone: string): TimeAxis {
  return {
    binUnit,
    planFetchWindow: (range) => {
      const edges = binEdges(binUnit, range, timeZone)
      return { start: edges[0]!, end: edges.at(-1)!, step: gridStep(edges) }
    },
    drawnTimeRange: (requested, served) => ({
      start: binStart(binUnit, requested.start, timeZone),
      end: requested.end,
      step: served.step
    }),
    drawnSamples: (drawn, served) =>
      hasUsableStep(served)
        ? foldedSampleIndices(binEdges(binUnit, drawn, timeZone), served)
        : null,
    minSpan: (hostMinimum, served) => Math.max(hostMinimum ?? 0, binnedZoomFloor(binUnit, served)),
    zoomFloor: (served) => binnedZoomFloor(binUnit, served)
  }
}

function binnedZoomFloor(binUnit: BinUnit, served: TimeRange | undefined): number {
  const bin = BIN_UNIT_SECONDS[binUnit]
  const step = served !== undefined && hasUsableStep(served) ? served.step : bin
  return Math.max(MIN_ZOOM_TIME_RANGE_SECONDS, Math.ceil(step / bin) * bin)
}
