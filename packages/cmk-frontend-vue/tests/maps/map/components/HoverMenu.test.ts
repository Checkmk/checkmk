/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, waitFor } from '@testing-library/vue'
import { describe, expect, it, vi } from 'vitest'

import HoverMenu from '@/maps/map/components/HoverMenu.vue'
import type { HoverAnchorRect } from '@/maps/map/composables/useObjectHoverMenu'

import { aState, anObject } from '../../support/fixtures'
import { fakeMapsServices, mapsGlobal } from '../../support/services'

// Embedded in the Checkmk page, the card's fixed overlay is contained by the
// content area (left of it the navigation, right of it the sidebar) rather than
// the viewport. jsdom lays nothing out and has a 1024px wide window, so stand in
// for the browser's measurements.
const FRAME = { left: 74, top: 0, width: 800, height: 700 }
const CARD = { width: 288, height: 160 }

function measureAs(frame: typeof FRAME, card: typeof CARD): void {
  const parent = document.createElement('div')
  parent.getBoundingClientRect = () =>
    ({ ...frame, right: frame.left + frame.width, bottom: frame.top + frame.height }) as DOMRect
  vi.spyOn(HTMLElement.prototype, 'offsetParent', 'get').mockReturnValue(parent)
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(card.width)
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(card.height)
}

async function renderPlaced(
  x: number,
  y: number,
  anchorRect: HoverAnchorRect | null
): Promise<CSSStyleDeclaration> {
  measureAs(FRAME, CARD)
  const { container } = render(HoverMenu, {
    props: {
      object: anObject({ id: 'o1', type: 'host', host_name: 'web01' }),
      state: undefined,
      x,
      y,
      anchorRect
    },
    global: mapsGlobal()
  })
  const root = container.querySelector<HTMLElement>('.maps-hover-menu')!
  // Hidden until the card is in the DOM and placed.
  await waitFor(() => expect(root.style.visibility).not.toBe('hidden'))
  return root.style
}

describe('HoverMenu placement', () => {
  it('opens at the pointer, in the frame coordinates rather than the viewport ones', async () => {
    const style = await renderPlaced(300, 200, { left: 270, top: 180, right: 310, bottom: 230 })

    // 300 (pointer, viewport) - 74 (frame left).
    expect(style.left).toBe('226px')
    expect(style.top).toBe('200px')
  })

  it('flips left of the object where the card would run under the sidebar', async () => {
    // The window still has room right of the pointer; the frame, which ends
    // where the sidebar begins, does not.
    const style = await renderPlaced(602, 200, { left: 570, top: 180, right: 610, bottom: 230 })

    // 570 (anchor left) - 288 (card width) - 8 (gap) - 74 (frame left).
    expect(style.left).toBe('200px')
  })

  it('stays in view while it follows the pointer', async () => {
    measureAs(FRAME, CARD)
    const { container, rerender } = render(HoverMenu, {
      props: { object: anObject({ id: 'o1', type: 'host' }), state: undefined, x: 300, y: 200 },
      global: mapsGlobal()
    })
    const root = container.querySelector<HTMLElement>('.maps-hover-menu')!
    await waitFor(() => expect(root.style.left).toBe('226px'))
    const seen: string[] = []
    new MutationObserver(() => seen.push(root.style.visibility)).observe(root, {
      attributes: true,
      attributeFilter: ['style']
    })

    await rerender({ x: 320, y: 200 })

    await waitFor(() => expect(root.style.left).toBe('246px'))
    expect(seen).not.toContain('hidden')
  })

  it('moves above the object once its details make it run past the bottom', async () => {
    // jsdom has no layout, so a resize is announced by hand.
    const resizes: (() => void)[] = []
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(onResize: ResizeObserverCallback) {
          resizes.push(() => onResize([], this as unknown as ResizeObserver))
        }
        observe(): void {}
        unobserve(): void {}
        disconnect(): void {}
      }
    )
    const style = await renderPlaced(300, 500, { left: 270, top: 480, right: 310, bottom: 530 })
    expect(style.top).toBe('500px')

    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(250)
    resizes.forEach((resize) => resize())

    // 480 (anchor top) - 8 (gap) - 250 (grown card height).
    await waitFor(() => expect(style.top).toBe('222px'))
  })
})

describe('HoverMenu state counts', () => {
  it('leaves out a summary with nothing to count', async () => {
    const { findByText, queryByText } = render(HoverMenu, {
      props: {
        object: anObject({ id: 'o1', type: 'hostgroup', group_name: 'web' }),
        state: aState({
          object_id: 'o1',
          type: 'hostgroup',
          state: 'OK',
          hosts_summary: { ok: 0, warning: 0, critical: 0, unknown: 0, pending: 0 },
          services_summary: { ok: 2, warning: 0, critical: 0, unknown: 0, pending: 0 }
        }),
        x: 0,
        y: 0,
        anchorRect: null
      },
      global: mapsGlobal()
    })
    await findByText('Services')
    expect(queryByText('Hosts')).toBeNull()
  })

  it('links the pending services like every other count', async () => {
    const { findByRole } = render(HoverMenu, {
      props: {
        object: anObject({ id: 'o1', type: 'host', host_name: 'web01' }),
        state: aState({
          object_id: 'o1',
          type: 'host',
          state: 'UP',
          services_summary: { ok: 1, warning: 0, critical: 0, unknown: 0, pending: 2 }
        }),
        x: 0,
        y: 0,
        anchorRect: null,
        checkmkUrl: 'http://h/SITE/check_mk/'
      },
      global: mapsGlobal()
    })

    const pending = await findByRole('link', { name: /PENDING/ })
    expect(decodeURIComponent(pending.getAttribute('href') ?? '')).toContain('stp=on')
  })

  it('links no count of a dynamic group of services, whose hosts have services it leaves out', async () => {
    const services = fakeMapsServices()
    const { findAllByText, queryByRole } = render(HoverMenu, {
      props: {
        object: anObject({
          id: 'd1',
          type: 'dyngroup',
          object_types: 'service',
          object_filter: 'Filter: state > 0'
        }),
        state: aState({
          object_id: 'd1',
          type: 'dyngroup',
          state: 'WARNING',
          services_summary: { ok: 0, warning: 2, critical: 0, unknown: 0, pending: 0 }
        }),
        x: 0,
        y: 0,
        anchorRect: null,
        connectionId: 'live_1',
        checkmkUrl: 'http://h/SITE/check_mk/'
      },
      global: mapsGlobal({}, services)
    })

    await findAllByText(/WARN/)
    expect(queryByRole('link', { name: /WARN/ })).not.toBeInTheDocument()
    expect(services.apis.objects.fetchDyngroupMembers).not.toHaveBeenCalled()
  })

  it('links the hosts of a geo map bundle as the daemon resolves them', async () => {
    const services = fakeMapsServices()
    vi.mocked(services.apis.mapStates.fetchBundleMembers).mockResolvedValue({
      hosts: ['web01', 'web03'],
      total: 2
    })
    const { findByRole } = render(HoverMenu, {
      props: {
        object: anObject({
          id: 'b1',
          type: 'dyngroup',
          bundle_kind: 'location',
          bundle_hosts: ['web01']
        }),
        state: aState({
          object_id: 'b1',
          type: 'dyngroup',
          state: 'DOWN',
          hosts_summary: { ok: 1, warning: 0, critical: 1, unknown: 0, pending: 0 }
        }),
        x: 0,
        y: 0,
        anchorRect: null,
        mapName: 'map1',
        checkmkUrl: 'http://h/SITE/check_mk/'
      },
      global: mapsGlobal({}, services)
    })

    const down = await findByRole('link', { name: /DOWN/ })
    expect(decodeURIComponent(down.getAttribute('href') ?? '')).toContain('web03')
    expect(services.apis.mapStates.fetchBundleMembers).toHaveBeenCalledWith('map1', 'b1')
  })

  it('links the hosts of the bundle it now shows', async () => {
    const services = fakeMapsServices()
    const bundle = (id: string, host: string) =>
      anObject({ id, type: 'dyngroup', bundle_kind: 'static', bundle_hosts: [host] })
    const state = (id: string) =>
      aState({
        object_id: id,
        type: 'dyngroup',
        state: 'DOWN',
        hosts_summary: { ok: 0, warning: 0, critical: 1, unknown: 0, pending: 0 }
      })
    const props = { x: 0, y: 0, anchorRect: null, checkmkUrl: 'http://h/SITE/check_mk/' }
    const { findByRole, rerender } = render(HoverMenu, {
      props: { ...props, object: bundle('a', 'web01'), state: state('a') },
      global: mapsGlobal({}, services)
    })
    await findByRole('link', { name: /DOWN/ })

    await rerender({ ...props, object: bundle('b', 'db01'), state: state('b') })

    await waitFor(async () => {
      const href = decodeURIComponent(
        (await findByRole('link', { name: /DOWN/ })).getAttribute('href') ?? ''
      )
      expect(href).toContain('db01')
    })
  })

  it('leaves the host links out when the bundle covers more hosts than listed', async () => {
    const services = fakeMapsServices()
    vi.mocked(services.apis.mapStates.fetchBundleMembers).mockResolvedValue({
      hosts: ['web01'],
      total: 2
    })
    const { findByText, queryByRole } = render(HoverMenu, {
      props: {
        object: anObject({ id: 'b1', type: 'dyngroup', bundle_kind: 'location', bundle_hosts: [] }),
        state: aState({
          object_id: 'b1',
          type: 'dyngroup',
          state: 'DOWN',
          hosts_summary: { ok: 1, warning: 0, critical: 1, unknown: 0, pending: 0 }
        }),
        x: 0,
        y: 0,
        anchorRect: null,
        mapName: 'map1',
        checkmkUrl: 'http://h/SITE/check_mk/'
      },
      global: mapsGlobal({}, services)
    })

    await findByText(/DOWN: 1/)
    await vi.waitFor(() => expect(services.apis.mapStates.fetchBundleMembers).toHaveBeenCalled())
    expect(queryByRole('link', { name: /DOWN/ })).toBeNull()
  })
})
