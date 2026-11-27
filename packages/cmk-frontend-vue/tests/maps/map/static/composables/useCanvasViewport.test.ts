/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { type EffectScope, effectScope, nextTick, shallowRef } from 'vue'

import { useCanvasViewport } from '@/maps/map/static/composables/useCanvasViewport'

import { aMap, newMapView } from '../../../support/fixtures'

/** Resizes an element and reports it, the way the browser would. */
let report: (target: Element, width: number, height: number) => void = () => {}

/** jsdom lays nothing out, so an element's client size is whatever was last reported. */
function sizedLike(element: HTMLElement, size: { width: number; height: number }): void {
  Object.defineProperty(element, 'clientWidth', { get: () => size.width })
  Object.defineProperty(element, 'clientHeight', { get: () => size.height })
}

const paneBox = { width: 1000, height: 600 }

class ReportingResizeObserver {
  constructor(callback: ResizeObserverCallback) {
    report = (target, width, height) => {
      paneBox.width = width
      paneBox.height = height
      callback(
        [
          {
            target,
            contentBoxSize: [{ inlineSize: width, blockSize: height }]
          } as unknown as ResizeObserverEntry
        ],
        this as unknown as ResizeObserver
      )
    }
  }
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

let scope: EffectScope | null = null
let pane: HTMLElement | null = null

afterEach(() => {
  scope?.stop()
  pane?.remove()
})

/** A canvas inside a 1000×600 scrolling pane, by default one the default renderer fills. */
async function viewportInPane(
  map = { classic: false, width: 1000, height: 600 },
  fillPane = false
) {
  vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
  const host = document.body.appendChild(document.createElement('div'))
  pane = host
  host.style.overflow = 'auto'
  paneBox.width = 1000
  paneBox.height = 600
  sizedLike(host, paneBox)
  const canvas = shallowRef<HTMLElement | null>(host.appendChild(document.createElement('div')))
  scope = effectScope()
  const viewport = scope.run(() =>
    useCanvasViewport({
      canvas,
      config: () => aMap({ name: 'm', view: newMapView('static') }),
      width: () => map.width,
      height: () => map.height,
      editMode: () => false,
      preview: () => false,
      classic: () => map.classic,
      fillPane: () => fillPane,
      centered: () => false,
      backgroundUrl: () => null,
      backgroundSize: () => null,
      backgroundLayout: () => null
    })
  )!
  await nextTick()
  return { pane: host, viewport }
}

function backgroundStyle(backgroundSize: { width: number; height: number } | null): string {
  const config = aMap({
    name: 'test',
    view: newMapView('static'),
    background_image: 'floor.png',
    objects: []
  })
  const local = effectScope()
  const viewport = local.run(() =>
    useCanvasViewport({
      canvas: shallowRef(null),
      config: () => config,
      width: () => 1150,
      height: () => 850,
      editMode: () => false,
      preview: () => false,
      classic: () => true,
      fillPane: () => false,
      centered: () => false,
      backgroundUrl: () => 'floor.png',
      backgroundSize: () => backgroundSize,
      backgroundLayout: () => null
    })
  )
  const style = viewport?.style.value.backgroundSize ?? ''
  local.stop()
  return style
}

describe('useCanvasViewport', () => {
  it('keeps the pane it had unzoomed while scrollbars shrink it under a zoom', async () => {
    const { pane, viewport } = await viewportInPane()

    viewport.zoom.value = 2
    report(pane, 985, 585)
    await nextTick()

    expect(viewport.restingPane.value).toEqual({ width: 1000, height: 600 })
    expect(viewport.style.value).toMatchObject({ width: '1000px', height: '600px', zoom: '2' })
  })

  it('follows the pane while unzoomed', async () => {
    const { pane, viewport } = await viewportInPane()

    report(pane, 800, 500)
    await nextTick()

    expect(viewport.restingPane.value).toEqual({ width: 800, height: 500 })
  })

  it('has nowhere to pan a classic map that fits its pane', async () => {
    const { viewport } = await viewportInPane({ classic: true, width: 800, height: 500 })

    expect(viewport.overflows.value).toBe(false)
  })

  it('pans a classic map wider than its pane', async () => {
    const { viewport } = await viewportInPane({ classic: true, width: 1200, height: 500 })

    expect(viewport.overflows.value).toBe(true)
  })

  // A NagVis map drawn for a smaller screen fills a wall at its proportions.
  it('scales a classic map up to fill its pane on a wall', async () => {
    const { viewport } = await viewportInPane({ classic: true, width: 500, height: 200 }, true)

    expect(viewport.style.value).toMatchObject({ width: '500px', height: '200px', zoom: '2' })
    expect(viewport.overflows.value).toBe(false)
  })

  it('scales a classic map down to fit its pane on a wall', async () => {
    const { viewport } = await viewportInPane({ classic: true, width: 2000, height: 600 }, true)

    expect(viewport.style.value).toMatchObject({ zoom: '0.5' })
    expect(viewport.overflows.value).toBe(false)
  })

  it('pans a map zoomed in', async () => {
    const { viewport } = await viewportInPane()

    viewport.zoom.value = 2

    expect(viewport.overflows.value).toBe(true)
  })

  // The canvas may be larger than the image when objects lie beyond it; the
  // image must not stretch along.
  it('draws a background at its own size where the renderer uses that size', () => {
    expect(backgroundStyle({ width: 640, height: 480 })).toBe('640px 480px')
  })

  it('stretches the background over the canvas until its size is known', () => {
    expect(backgroundStyle(null)).toBe('100% 100%')
  })
})
