/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

const OLDEST_OPACITY = 0.5

/** Fades what the plot holds from half opacity at its left edge to full at its right edge. */
export function fadeTowardsPast(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number
): void {
  const fade = ctx.createLinearGradient(0, 0, width, 0)
  fade.addColorStop(0, `rgb(0 0 0 / ${OLDEST_OPACITY})`)
  fade.addColorStop(1, 'rgb(0 0 0)')

  ctx.save()
  ctx.globalCompositeOperation = 'destination-in'
  ctx.fillStyle = fade
  ctx.fillRect(0, 0, width, height)
  ctx.restore()
}
