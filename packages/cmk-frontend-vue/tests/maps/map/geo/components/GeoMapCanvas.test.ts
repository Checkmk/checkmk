/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { describe, expect, it, vi } from 'vitest'
import { defineComponent, ref } from 'vue'

import GeoMapCanvas from '@/maps/map/geo/components/GeoMapCanvas.vue'
import type { MapConfig, MapElement, ObjectState } from '@/maps/types/api'

import { aMap, aState, anObject, newMapView } from '../../../support/fixtures'
import { mapsGlobal } from '../../../support/services'

// Minimal Leaflet stand-in covering exactly what the canvas touches while
// mounting (L.map / TileLayer / divIcon / marker) and unmounting (map.remove).
// jsdom has no layout, so nothing is positioned for real.
//
// A marker's icon element is the one the canvas handed to ``divIcon`` as
// ``html``, and adding the marker puts it into the map container — the contract
// real Leaflet's DivIcon follows, and the one the Vue layer teleports into.
const leaflet = vi.hoisted(() => {
  let mapContainer: HTMLElement | null = null
  const attribution = document.createElement('div')
  const mapStub = {
    attributionControl: { setPosition: vi.fn(), getContainer: vi.fn(() => attribution) },
    on: vi.fn(),
    remove: vi.fn(),
    getPane: vi.fn(() => undefined),
    getContainer: vi.fn(() => mapContainer ?? document.body),
    fitBounds: vi.fn(),
    getCenter: vi.fn(() => ({ wrap: () => ({ lat: 51, lng: 10 }) })),
    getZoom: vi.fn(() => 5),
    setView: vi.fn(),
    getBounds: vi.fn(() => ({ contains: () => true })),
    panTo: vi.fn(),
    zoomIn: vi.fn(),
    zoomOut: vi.fn(),
    invalidateSize: vi.fn(),
    boxZoom: { disable: vi.fn() },
    dragging: { enable: vi.fn(), disable: vi.fn() },
    mouseEventToContainerPoint: vi.fn(() => ({ x: 0, y: 0 })),
    latLngToContainerPoint: vi.fn(() => ({ x: 0, y: 0, distanceTo: () => 0 })),
    containerPointToLatLng: vi.fn(() => ({ lat: 0, lng: 0 }))
  }
  const makeMarker = (_at: unknown, options?: { icon?: { html?: HTMLElement } }) => {
    const element = options?.icon?.html ?? document.createElement('div')
    const marker = {
      on: vi.fn(),
      addTo: vi.fn(() => {
        ;(mapContainer ?? document.body).appendChild(element)
        return marker
      }),
      remove: vi.fn(() => element.remove()),
      setLatLng: vi.fn(),
      setIcon: vi.fn(),
      setZIndexOffset: vi.fn(),
      getLatLng: vi.fn(() => ({ lat: 0, lng: 0 })),
      getElement: vi.fn(() => element),
      dragging: { enable: vi.fn(), disable: vi.fn() }
    }
    return marker
  }
  const makePolyline = () => ({
    on: vi.fn(),
    addTo: vi.fn().mockReturnThis(),
    remove: vi.fn(),
    setLatLngs: vi.fn(),
    setStyle: vi.fn(),
    bringToFront: vi.fn(),
    getElement: vi.fn(() => null)
  })
  class TileLayer {
    addTo = vi.fn().mockReturnThis()
    remove = vi.fn()
  }
  const L = {
    map: vi.fn((element: HTMLElement) => {
      mapContainer = element
      return mapStub
    }),
    TileLayer,
    marker: vi.fn(makeMarker),
    polyline: vi.fn(makePolyline),
    divIcon: vi.fn((options: { html?: HTMLElement }) => options),
    point: vi.fn((x: number, y: number) => ({ x, y, distanceTo: () => 0 })),
    latLngBounds: vi.fn((points: unknown) => points),
    DomEvent: { stopPropagation: vi.fn(), preventDefault: vi.fn() }
  }
  return { L, mapStub, attribution }
})

vi.mock('leaflet', () => ({ default: leaflet.L }))

const sampleConfig = (): MapConfig =>
  aMap({
    name: 'geo',
    alias: 'Geo',
    icon_size: 30,
    connection_id: 'test',
    rotation_interval: 0,
    sort_order: 0,
    click_action: 'link',
    view: newMapView('geo'),
    objects: [
      anObject({
        id: 'h1',
        type: 'host',
        lat: 52.52,
        lng: 13.405,
        host_name: 'berlin-host',
        z: 1
      })
    ]
  })

const sampleStates: Record<string, ObjectState> = {
  h1: aState({
    object_id: 'h1',
    type: 'host',
    state: 'UP',
    output: 'PING OK',
    perf_data: '',
    acknowledged: false,
    in_downtime: false,
    stale: false
  })
}

const baseProps = {
  config: sampleConfig(),
  states: sampleStates,
  editMode: false,
  placing: false,
  picking: false,
  selectedObjectId: null,
  selectedIds: [],
  filterNeedle: '',
  problemsOnly: false,
  preview: false,
  checkmkUrl: null
}

/** Mounts the canvas under a host that records the object-click contract. */
function renderCanvas() {
  const clicked = ref<MapElement | null>(null)
  render(
    defineComponent({
      components: { GeoMapCanvas },
      setup() {
        const props = { ...baseProps, config: sampleConfig() }
        return {
          props,
          onObjectClick: (object: MapElement) => {
            clicked.value = object
          }
        }
      },
      template: `<GeoMapCanvas v-bind="props" @object-click="onObjectClick" />`
    }),
    { global: mapsGlobal() }
  )
  return { clicked }
}

describe('GeoMapCanvas', () => {
  it('mounts a Leaflet map and puts one accessible marker per geo object on it', async () => {
    const { unmount } = render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config: sampleConfig() }
    })
    // The marker's accessible name is "<name>, <state word>", rendered into the
    // marker's element by the Vue layer once the map has been set up.
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'berlin-host, Up' })).toBeInTheDocument()
    )

    // Where the marker sits is Leaflet's business and has no representation in
    // the DOM, so the coordinates it was placed at are read off the call.
    expect(leaflet.L.marker).toHaveBeenCalledTimes(1)
    expect(leaflet.L.marker).toHaveBeenCalledWith([52.52, 13.405], expect.anything())
    // The action bar anchors on the object id, so it has to be on the marker.
    const marker = screen.getByRole('button', { name: 'berlin-host, Up' })
    expect(marker.dataset['objectId']).toBe('h1')

    unmount()
    expect(leaflet.mapStub.remove).toHaveBeenCalledTimes(1)
  })

  it('leaves an object without a problem off a map showing only problems', async () => {
    const config = aMap({
      ...sampleConfig(),
      objects: [
        ...sampleConfig().objects,
        anObject({ id: 'h2', type: 'host', lat: 48.1, lng: 11.6, host_name: 'munich-host', z: 1 })
      ]
    })
    const states = {
      ...sampleStates,
      h2: aState({ object_id: 'h2', type: 'host', state: 'DOWN' })
    }
    render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config, states, problemsOnly: true }
    })

    expect(await screen.findByRole('button', { name: 'munich-host, Down' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'berlin-host, Up' })).toBeNull()
  })

  it('keeps every object in the editor, where only problems would hide what is edited', async () => {
    render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config: sampleConfig(), problemsOnly: true, editMode: true }
    })

    expect(await screen.findByRole('button', { name: 'berlin-host, Up' })).toBeInTheDocument()
  })

  it('reports a click on a marker as a click on its object', async () => {
    const user = userEvent.setup()
    const { clicked } = renderCanvas()

    await user.click(await screen.findByRole('button', { name: 'berlin-host, Up' }))

    expect(clicked.value).toMatchObject({ id: 'h1', type: 'host', host_name: 'berlin-host' })
  })

  it('reaches the same object without a pointer: focus the marker, press Enter', async () => {
    // Pins the accessibility path: a marker is reachable and activatable by
    // keyboard, which is what makes a geo map operable without a mouse.
    const user = userEvent.setup()
    const { clicked } = renderCanvas()

    const marker = await screen.findByRole('button', { name: 'berlin-host, Up' })
    marker.focus()
    await user.keyboard('{Enter}')

    expect(clicked.value).toMatchObject({ id: 'h1', type: 'host' })
  })

  it('unmounts cleanly even before the async mount setup resolved', async () => {
    const { container, unmount } = render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config: sampleConfig() }
    })
    unmount()
    // A stray rejection or late sync against the torn-down map would fail the
    // test; the container must be empty after unmount.
    await waitFor(() => expect(container.innerHTML).toBe(''))
  })

  const renderTextbox = async (
    renderMode: MapConfig['render_mode'] = 'default',
    size: Pick<MapElement, 'textbox_width' | 'textbox_height'> = {}
  ): Promise<void> => {
    leaflet.L.marker.mockClear()
    const textbox = anObject({ id: 't1', type: 'textbox', lat: 53.55, lng: 9.99, ...size })
    render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: {
        ...baseProps,
        config: aMap({ ...sampleConfig(), render_mode: renderMode, objects: [textbox] })
      }
    })
    await waitFor(() => expect(leaflet.L.marker).toHaveBeenCalledTimes(1))
  }

  it('leaves the size of a text box to its text rather than to Leaflet', async () => {
    await renderTextbox()
    const [, options] = leaflet.L.marker.mock.calls[0]!

    expect((options as { icon: object }).icon).toHaveProperty('iconSize', undefined)
    await waitFor(() =>
      expect(document.querySelector('[data-object-id="t1"]')?.classList).toContain(
        'maps-geo-map-marker--own-size'
      )
    )
  })

  /** The axes the text box's marker is centered on. */
  const centeredAxes = async (
    renderMode: MapConfig['render_mode'],
    size: Pick<MapElement, 'textbox_width' | 'textbox_height'>
  ): Promise<string[]> => {
    await renderTextbox(renderMode, size)
    const marker = await waitFor(() => {
      const element = document.querySelector<HTMLElement>('[data-object-id="t1"]')
      expect(element).not.toBeNull()
      return element!
    })
    return ['x', 'y'].filter((axis) =>
      marker.classList.contains(`maps-geo-map-marker--centered-${axis}`)
    )
  }

  it('hangs a text box by its top-left corner', async () => {
    expect(await centeredAxes('default', { textbox_width: 120, textbox_height: 30 })).toEqual([])
  })

  it('centers the text box of a map migrated from NagVis on its coordinate', async () => {
    expect(
      await centeredAxes('nagvis_classic', { textbox_width: 120, textbox_height: 30 })
    ).toEqual(['x', 'y'])
  })

  // NagVis halves the width and the height it was given, each on its own.
  it('centers a migrated text box only along the axes NagVis gave it a size for', async () => {
    expect(await centeredAxes('nagvis_classic', { textbox_width: 120 })).toEqual(['x'])
  })

  // Its text is the object, so all of the text takes the pointer.
  it('sizes the marker of a text-only object by its text, centered on its coordinate', async () => {
    leaflet.L.marker.mockClear()
    const host = anObject({
      id: 'h1',
      type: 'host',
      host_name: 'web',
      lat: 53.55,
      lng: 9.99,
      display: { mode: 'text', state_border: false, state_background: false }
    })
    render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config: aMap({ ...sampleConfig(), objects: [host] }) }
    })
    await waitFor(() => expect(leaflet.L.marker).toHaveBeenCalledTimes(1))
    const [, options] = leaflet.L.marker.mock.calls[0]!
    const marker = await waitFor(() => {
      const element = document.querySelector<HTMLElement>('[data-object-id="h1"]')
      expect(element).not.toBeNull()
      return element!
    })

    expect((options as { icon: object }).icon).toHaveProperty('iconSize', undefined)
    expect(
      ['x', 'y'].filter((axis) =>
        marker.classList.contains(`maps-geo-map-marker--centered-${axis}`)
      )
    ).toEqual(['x', 'y'])
  })

  // Leaflet stacks markers by their screen row, so on a shared coordinate it
  // would be chance whether the DOWN host shows or an UP one covers it.
  it('stacks the more severe of two overlapping markers on top', async () => {
    leaflet.L.marker.mockClear()
    const at = { lat: 52.52, lng: 13.405 }
    const config = aMap({
      ...sampleConfig(),
      objects: [
        anObject({ id: 'up', type: 'host', host_name: 'up-host', ...at }),
        anObject({ id: 'down', type: 'host', host_name: 'down-host', ...at })
      ]
    })
    const states = (
      up: ObjectState['state'],
      down: ObjectState['state']
    ): Record<string, ObjectState> => ({
      up: aState({ object_id: 'up', type: 'host', state: up }),
      down: aState({ object_id: 'down', type: 'host', state: down })
    })
    const { rerender } = render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config, states: states('UP', 'DOWN') }
    })
    await waitFor(() => expect(leaflet.L.marker).toHaveBeenCalledTimes(2))
    const [upMarker, downMarker] = leaflet.L.marker.mock.results.map((result) => result.value)
    const [upOptions, downOptions] = leaflet.L.marker.mock.calls.map(
      ([, options]) => options as { zIndexOffset: number }
    )

    expect(downOptions!.zIndexOffset).toBeGreaterThan(upOptions!.zIndexOffset)

    await rerender({ states: states('DOWN', 'UP') })

    const lastOffset = (marker: { setZIndexOffset: { mock: { calls: number[][] } } }) =>
      marker.setZIndexOffset.mock.calls.at(-1)![0]!
    expect(lastOffset(upMarker)).toBeGreaterThan(lastOffset(downMarker))
  })

  // The tile licence wants it legible, and bottom right is under the edit button.
  it('puts the tile attribution bottom left, where the theme can reach it', async () => {
    render(GeoMapCanvas, {
      global: mapsGlobal(),
      props: { ...baseProps, config: sampleConfig() }
    })

    await waitFor(() =>
      expect(leaflet.mapStub.attributionControl.setPosition).toHaveBeenCalledWith('bottomleft')
    )
    expect(leaflet.attribution.classList).toContain('maps-geo-map-canvas__attribution')
  })
})
