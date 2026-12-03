/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { Metric } from './TimeSeriesGraph'

/**
 * The metrics as they read down the graph: lines above the areas and bars they overlay, a stack's top
 * layer first, the mirrored lower half below the upward one. Legend and tooltip both list in
 * this order. The input is the draw order, which stacks bottom-up.
 */
export function orderMetricsTopToBottom(metrics: Metric[]): Metric[] {
  const upwardDrawnBottomUp = metrics.filter((metric) => !metric.render.inverse)
  const mirroredDrawnTopDown = metrics.filter((metric) => metric.render.inverse)
  return [
    ...topmostFirst(upwardDrawnBottomUp.filter(isLine)),
    ...topmostFirst(upwardDrawnBottomUp.filter(isArea)),
    ...topmostFirst(upwardDrawnBottomUp.filter(isBar)),
    ...mirroredDrawnTopDown.filter(isBar),
    ...mirroredDrawnTopDown.filter(isArea),
    ...mirroredDrawnTopDown.filter(isLine)
  ]
}

function isLine(metric: Metric): boolean {
  return metric.render.shape === 'line'
}

function isArea(metric: Metric): boolean {
  return metric.render.shape === 'area'
}

function isBar(metric: Metric): boolean {
  return metric.render.shape === 'bar'
}

function topmostFirst(seriesInDrawOrder: Metric[]): Metric[] {
  return [...seriesInDrawOrder].reverse()
}
