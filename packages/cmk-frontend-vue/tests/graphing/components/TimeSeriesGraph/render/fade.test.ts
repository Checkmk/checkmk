/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, test } from 'vitest'

import { fadeTowardsPast } from '@/graphing/components/TimeSeriesGraph/render/fade'

interface RecordedFill {
  rect: [number, number, number, number]
  fillStyle: unknown
  globalCompositeOperation: GlobalCompositeOperation
}

function makeRecordingCtx() {
  const fills: RecordedFill[] = []
  const recorder = {
    fillStyle: '' as unknown,
    globalCompositeOperation: 'source-over' as GlobalCompositeOperation,
    save() {},
    restore() {},
    createLinearGradient(x0: number, y0: number, x1: number, y1: number) {
      const stops: Array<[number, string]> = []
      return {
        from: [x0, y0],
        to: [x1, y1],
        stops,
        addColorStop(offset: number, color: string) {
          stops.push([offset, color])
        }
      }
    },
    fillRect(x: number, y: number, width: number, height: number) {
      fills.push({
        rect: [x, y, width, height],
        fillStyle: recorder.fillStyle,
        globalCompositeOperation: recorder.globalCompositeOperation
      })
    }
  }
  return { ctx: recorder as unknown as CanvasRenderingContext2D, fills }
}

describe('fadeTowardsPast', () => {
  test('keeps the plot from half opacity at the left edge to full opacity at the right edge', () => {
    const { ctx, fills } = makeRecordingCtx()

    fadeTowardsPast(ctx, 400, 120)

    expect(fills).toEqual([
      {
        rect: [0, 0, 400, 120],
        fillStyle: expect.objectContaining({
          from: [0, 0],
          to: [400, 0],
          stops: [
            [0, 'rgb(0 0 0 / 0.5)'],
            [1, 'rgb(0 0 0)']
          ]
        }),
        globalCompositeOperation: 'destination-in'
      }
    ])
  })
})
