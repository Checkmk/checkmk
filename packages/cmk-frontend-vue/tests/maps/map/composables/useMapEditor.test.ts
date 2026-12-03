/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
// @vitest-environment jsdom
import { CmkApiError } from 'cmk-ui-library/lib/error'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { type MapEditor, useMapEditor } from '@/maps/map/composables/useMapEditor'
import { GRID_MAX_PER_MAP } from '@/maps/map/static/gridMembers'
import type { MapConfig, MapElement } from '@/maps/types/api'

import { aMap, anObject } from '../../support/fixtures'
import { fakeMapsServices, runWithServices } from '../../support/services'

function makeObject(o: Partial<MapElement> & { id: string; type: string }): MapElement {
  return o as MapElement
}

// A canvas element whose mouse→map mapping is the identity (rect at origin,
// no native-image dims so the scroll-based branch in _mouseToCanvas applies).
function makeCanvas(): HTMLElement {
  const el = document.createElement('div')
  document.body.appendChild(el)
  el.getBoundingClientRect = () =>
    ({ left: 0, top: 0, width: 1000, height: 1000, right: 1000, bottom: 1000 }) as DOMRect
  return el
}

function mouse(clientX: number, clientY: number): MouseEvent {
  return new MouseEvent('mousedown', { clientX, clientY })
}

describe('useMapEditor line drag — bound endpoints', () => {
  afterEach(() => {
    // End any in-flight drag so the composable tears down its document
    // listeners before the canvas element is removed (avoids a cross-test leak).
    document.dispatchEvent(new MouseEvent('mouseup'))
    document.body.innerHTML = ''
  })

  // Regression: a line bound to an object renders at the object's *live*
  // position (MapCanvas.boundCoordsFor), but the line's stored x/y is only a
  // bind-time fallback. After the object moves, that stored coordinate is stale.
  // Grabbing the line must seed the drag from the live object, not the stale
  // coordinate, or the endpoint snaps wildly across the canvas.
  function mapWithStaleBoundLine(): MapConfig {
    const host = makeObject({ id: 'host1', type: 'host', x: 500, y: 400 })
    const line = makeObject({
      id: 'line1',
      type: 'line',
      // Stale bind-time coordinate — the host has since moved to (500, 400).
      x: 200,
      y: 100,
      x2: 700,
      y2: 600,
      start_ref: 'host1',
      end_ref: null
    })
    return { objects: [host, line] } as unknown as MapConfig
  }

  it('seeds a move drag of a bound line from the live object, not the stale stored coord', () => {
    const services = fakeMapsServices()
    const map = mapWithStaleBoundLine()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())
    const line = map.objects.find((o) => o.id === 'line1')!

    editor.startLineDrag(mouse(300, 300), line, 'move', makeCanvas(), null)

    const seeded = editor.lineDragPositions['line1']!
    expect(seeded.x).toBe(500) // live host x, not stale 200
    expect(seeded.y).toBe(400) // live host y, not stale 100
  })

  it('keeps the bound endpoint glued to the live object while the line is moved', () => {
    const services = fakeMapsServices()
    const map = mapWithStaleBoundLine()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())
    const line = map.objects.find((o) => o.id === 'line1')!

    editor.startLineDrag(mouse(300, 300), line, 'move', makeCanvas(), null)
    document.dispatchEvent(new MouseEvent('mousemove', { clientX: 360, clientY: 320 }))

    const dragged = editor.lineDragPositions['line1']!
    // Bound start stays on the host; the free end follows the cursor delta.
    expect(dragged.x).toBe(500)
    expect(dragged.y).toBe(400)
    expect(dragged.x2).toBe(760) // 700 + 60
    expect(dragged.y2).toBe(620) // 600 + 20
  })

  it('seeds a start-handle drag of a bound endpoint from the live object', () => {
    const services = fakeMapsServices()
    const map = mapWithStaleBoundLine()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())
    const line = map.objects.find((o) => o.id === 'line1')!

    editor.startLineDrag(mouse(300, 300), line, 'start', makeCanvas(), null)

    const seeded = editor.lineDragPositions['line1']!
    expect(seeded.x).toBe(500)
    expect(seeded.y).toBe(400)
  })
})

// Regression: placing runs from a canvas click, long after the component that
// called ``useMapEditor`` finished setting up. Anything the placement path
// injects has to be resolved at setup time — a ``useSettings()`` inside
// ``placeAt`` throws "no provider for MapsServices" and the object never lands.
describe('useMapEditor placing — services resolved outside setup', () => {
  const emptyMap = () => ({ objects: [] }) as unknown as MapConfig

  it('places a host from a canvas click after setup has finished', async () => {
    const services = fakeMapsServices()
    const map = emptyMap()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'host'
    editor.draft.host_name = 'heute'
    editor.startPlacing()
    await editor.placeAt(120, 80)

    expect(map.objects).toHaveLength(1)
    expect(map.objects[0]).toMatchObject({ type: 'host', host_name: 'heute', x: 120, y: 80 })
  })

  it.each([
    { draft: { type: 'host', host_name: 'heute' }, counts: true },
    { draft: { type: 'hostgroup', group_name: 'linux' }, counts: true },
    { draft: { type: 'dyngroup', object_types: 'host' }, counts: true },
    { draft: { type: 'dyngroup', object_types: 'service' }, counts: false },
    { draft: { type: 'servicegroup', group_name: 'web' }, counts: false }
  ] as const)(
    "has a new $draft.type count its hosts' services as NagVis does: $counts",
    async ({ draft, counts }) => {
      const services = fakeMapsServices()
      const map = emptyMap()
      services.maps.currentMap.value = map
      const editor = runWithServices(services, () => useMapEditor())

      Object.assign(editor.draft, draft)
      editor.startPlacing()
      await editor.placeAt(120, 80)

      expect(map.objects[0]).toMatchObject({ recognize_services: counts })
    }
  )

  it('has a new map link move on in the same tab, as a NagVis map link does', async () => {
    const services = fakeMapsServices()
    const map = emptyMap()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'map'
    editor.draft.map_name = 'floor-2'
    editor.startPlacing()
    await editor.placeAt(120, 80)

    expect(map.objects[0]).toMatchObject({ type: 'map', url_target: '_self' })
  })

  it('places a geo object from a map click after setup has finished', async () => {
    const services = fakeMapsServices()
    const map = emptyMap()
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'host'
    editor.draft.host_name = 'heute'
    editor.startPlacing()
    await editor.placeAtLatLng(48.1, 11.6)

    expect(map.objects).toHaveLength(1)
    expect(map.objects[0]).toMatchObject({ type: 'host', lat: 48.1, lng: 11.6 })
  })

  it('keeps the draft and leaves the object out when the server refuses it', async () => {
    const services = fakeMapsServices()
    const map = aMap({ objects: [] })
    services.maps.currentMap.value = map
    vi.mocked(services.apis.mapConfig.update).mockRejectedValueOnce(
      new CmkApiError('HTTP 400', null, '', 400, { detail: 'A map takes at most 4 MiB.' })
    )
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'grid'
    editor.draft.object_filter = 'Filter: nosuch = x\n'
    editor.startPlacing()
    await editor.placeAt(120, 80)

    expect(map.objects).toEqual([])
    expect(editor.draft).toMatchObject({ type: 'grid', object_filter: 'Filter: nosuch = x\n' })
    expect(editor.placedCount.value).toBe(0)
    expect(editor.placeRefusal.value).toEqual({
      atFilter: null,
      text: 'A map takes at most 4 MiB.'
    })
  })

  it("spaces a new grid's objects by the map's icon size", async () => {
    const services = fakeMapsServices()
    const map = aMap({ objects: [], icon_size: 40 })
    services.maps.currentMap.value = map
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'grid'
    editor.startPlacing()
    await editor.placeAt(120, 80)

    expect(map.objects[0]).toMatchObject({ type: 'grid', grid_offset_x: 60, grid_offset_y: 60 })
  })

  it('tells a refused filter at the filter, found among the objects the map saves', async () => {
    const services = fakeMapsServices()
    // Shown on the map, but left out of what is saved and so of the server's count.
    services.maps.currentMap.value = aMap({
      objects: [anObject({ id: 'auto:web01', type: 'host', host_name: 'web01' })]
    })
    vi.mocked(services.apis.mapConfig.update).mockRejectedValueOnce(
      new CmkApiError('HTTP 400', null, '', 400, {
        detail: 'These fields have problems: body.config.objects.0.binding.object_filter',
        fields: {
          'body.config.objects.0.binding.object_filter': {
            type: 'value_error',
            msg: "unknown column 'nosuch'",
            loc: ['body', 'config', 'objects', 0, 'binding', 'object_filter']
          }
        }
      })
    )
    const editor = runWithServices(services, () => useMapEditor())

    editor.draft.type = 'grid'
    editor.draft.object_filter = 'Filter: nosuch = x\n'
    editor.startPlacing()
    await editor.placeAt(120, 80)

    expect(editor.placeRefusal.value).toEqual({
      atFilter: { filter: 'Filter: nosuch = x\n', message: "unknown column 'nosuch'" },
      text: null
    })
  })
})

describe('useMapEditor placing — the draft it was armed for', () => {
  /**
   * A draft that names a host, armed for placement. The tick between filling
   * the draft in and pressing the button is what the operator's own pause is:
   * arming in the same batch as picking the type would be disarmed by the very
   * watcher under test.
   */
  async function armedEditor() {
    const services = fakeMapsServices()
    services.maps.currentMap.value = { objects: [] } as unknown as MapConfig
    const editor = runWithServices(services, () => useMapEditor())
    editor.draft.type = 'host'
    editor.draft.host_name = 'web01'
    await nextTick()
    editor.startPlacing()
    return editor
  }

  it('stays armed while the draft still names what it shows', async () => {
    const editor = await armedEditor()

    editor.draft.host_name = 'web02'
    await nextTick()

    expect(editor.placing.value).toBe(true)
  })

  // Otherwise the next canvas click drops a hostgroup with no group behind it:
  // the place button is disabled by then, but the canvas was already armed.
  it('disarms when a type change leaves the draft without its binding', async () => {
    const editor = await armedEditor()

    editor.draft.type = 'hostgroup'
    await nextTick()

    expect(editor.placing.value).toBe(false)
  })

  // A textbox needs no binding, so it stays placeable — but the click was aimed
  // at a host, and dropping a textbox there instead is not what was asked for.
  it('disarms on a type change even when the new type needs no binding', async () => {
    const editor = await armedEditor()

    editor.draft.type = 'textbox'
    await nextTick()

    expect(editor.placing.value).toBe(false)
  })

  it('disarms when the binding it was armed for is emptied', async () => {
    const editor = await armedEditor()

    editor.draft.host_name = ''
    await nextTick()

    expect(editor.placing.value).toBe(false)
  })
})

// The server stamps the linked map's title onto every object it serves, so a
// link the operator re-points in the editor would keep captioning itself with
// the previous target until the map is loaded again.
describe('useMapEditor map links — the caption follows the target', () => {
  function editorWithLink(
    listed: { name: string; alias: string }[] = [
      { name: 'dc_1', alias: 'Datacenter 1' },
      { name: 'dc_2', alias: 'Datacenter 2' }
    ]
  ): { link: MapElement; editor: MapEditor } {
    const services = fakeMapsServices()
    const link = makeObject({
      id: 'link1',
      type: 'map',
      map_name: 'dc_1',
      map_title: 'Datacenter 1'
    })
    services.maps.currentMap.value = { objects: [link] } as unknown as MapConfig
    services.maps.maps.value = listed as typeof services.maps.maps.value
    return {
      link,
      editor: runWithServices(services, () => useMapEditor())
    }
  }

  it('re-stamps the title when the link is pointed at another map', () => {
    const { link, editor } = editorWithLink()

    editor.updateObjectProperties('link1', { map_name: 'dc_2' })

    expect(link.map_title).toBe('Datacenter 2')
  })

  it('names the link by its id where the new target is none the operator can see', () => {
    const { link, editor } = editorWithLink()

    editor.updateObjectProperties('link1', { map_name: 'private_map' })

    expect(link.map_title).toBe('private_map')
  })

  it('keeps the title of the map it still links to while the list is not loaded', () => {
    const { link, editor } = editorWithLink([])

    editor.updateObjectProperties('link1', { start_ref: null, end_ref: null })

    expect(link.map_title).toBe('Datacenter 1')
  })

  it('puts the link back as it was, its title included', () => {
    const { link, editor } = editorWithLink()

    editor.updateObjectProperties('link1', { map_name: 'dc_2' })()

    expect([link.map_name, link.map_title]).toEqual(['dc_1', 'Datacenter 1'])
  })
})

describe('useMapEditor — geo coordinates', () => {
  it('stores a moved object to six decimals', () => {
    const services = fakeMapsServices()
    const host = makeObject({ id: 'host1', type: 'host', lat: 51, lng: 10 })
    services.maps.currentMap.value = { objects: [host] } as unknown as MapConfig
    const editor = runWithServices(services, () => useMapEditor())

    editor.moveObjectToLatLng('host1', 51.83512345678912, 8.342219876543)

    expect([host.lat, host.lng]).toEqual([51.835123, 8.34222])
  })

  it('stores a duplicate to six decimals', async () => {
    const services = fakeMapsServices()
    const host = makeObject({ id: 'host1', type: 'host', lat: 51.1, lng: 52.3 })
    services.maps.currentMap.value = { objects: [host] } as unknown as MapConfig
    const editor = runWithServices(services, () => useMapEditor())

    editor.selectObject('host1')
    await editor.duplicateSelected()

    const clone = services.maps.currentMap.value.objects[1]!
    expect([clone.lat, clone.lng]).toEqual([51.05, 52.35])
  })
})

describe('useMapEditor — grid members', () => {
  function editorOn(objects: MapElement[]) {
    const services = fakeMapsServices()
    services.maps.currentMap.value = aMap({ objects })
    const editor = runWithServices(services, () => useMapEditor())
    editor.toggleEditMode()
    return { editor, services, objects: () => services.maps.currentMap.value!.objects }
  }

  const grid = () => makeObject({ id: 'g', type: 'grid', x: 20, y: 700 })
  const gridMember = () =>
    makeObject({
      id: 'auto:grid:g:web',
      type: 'host',
      host_name: 'web',
      grid_id: 'g',
      x: 20,
      y: 700
    })

  it('selects the grid for a member, by click or by marquee', () => {
    const { editor } = editorOn([grid(), gridMember(), makeObject({ id: 'core', type: 'host' })])

    editor.selectObject('auto:grid:g:web')
    expect(editor.selectedIds.value).toEqual(['g'])

    editor.selectObjects(['auto:grid:g:web', 'g', 'core'])
    expect(editor.selectedIds.value).toEqual(['g', 'core'])
  })

  it('still selects the hosts a geo map adds, so they can be bundled', () => {
    const { editor } = editorOn([makeObject({ id: 'auto:db01', type: 'host' })])

    editor.selectObject('auto:db01')

    expect(editor.selectedIds.value).toEqual(['auto:db01'])
  })

  it('binds a bundle by the names of its hosts alone', async () => {
    const { editor, objects } = editorOn([
      makeObject({ id: 'h1', type: 'host', host_name: 'web01', lat: 50, lng: 8 }),
      makeObject({ id: 'h2', type: 'host', host_name: 'web02', lat: 50, lng: 8 })
    ])
    editor.selectObjects(['h1', 'h2'])

    await editor.bundleSelected('Web', 'static')

    const bundle = objects().find((o) => o.type === 'dyngroup')
    expect(bundle).toMatchObject({ bundle_kind: 'static', bundle_hosts: ['web01', 'web02'] })
    expect(bundle).not.toHaveProperty('object_filter')
  })

  it('pins a dropped member as an object of the map, out of its grid', async () => {
    const { editor, objects } = editorOn([grid(), gridMember()])

    await editor.saveObjectPosition('auto:grid:g:web', 300, 200)

    const pinned = objects()[1]
    expect(pinned).toMatchObject({ type: 'host', host_name: 'web', grid_id: 'g', x: 300, y: 200 })
    expect(pinned!.id).toMatch(/^host_/)
  })

  it('pins a member beside its grid without a drag', async () => {
    const { editor, objects } = editorOn([grid(), gridMember()])

    await editor.pinGridMember('auto:grid:g:web')

    expect(objects()[1]).toMatchObject({ host_name: 'web', grid_id: 'g', x: 50, y: 700 })
  })

  it('lets go of what was pinned out of a deleted grid', async () => {
    const { editor, objects } = editorOn([
      grid(),
      makeObject({ id: 'pinned', type: 'host', host_name: 'web', grid_id: 'g' })
    ])

    editor.selectObject('g')
    await editor.deleteAllSelected()

    expect(objects().map((o) => [o.id, o.grid_id])).toEqual([['pinned', null]])
  })

  it('lays a grid out by its grip without saving it', async () => {
    const { editor, services, objects } = editorOn([grid(), gridMember()])

    editor.previewGridColumns('g', 4)
    await services.maps.flushSave()

    expect(objects()[0]!.grid_per_row).toBe(4)
    expect(services.apis.mapConfig.update).not.toHaveBeenCalled()
  })

  it('puts a duplicated grid below the original, clear of other grids', async () => {
    const { editor, objects } = editorOn([
      grid(),
      gridMember(),
      makeObject({ id: 'h', type: 'grid', x: 40, y: 760 })
    ])

    editor.selectObject('g')
    await editor.duplicateSelected()

    expect(objects().at(-1)).toMatchObject({ x: 50, y: 820 })
  })

  const fullOfGrids = () =>
    Array.from({ length: GRID_MAX_PER_MAP }, (_, i) =>
      makeObject({ id: `g${i}`, type: 'grid', x: 20, y: 100 * i })
    )

  it('refuses to duplicate a grid on a map that has as many as it takes', async () => {
    const { editor, services, objects } = editorOn(fullOfGrids())

    editor.selectObject('g0')
    await editor.duplicateSelected()

    expect(objects()).toHaveLength(GRID_MAX_PER_MAP)
    expect(services.toasts.toasts.value.at(-1)).toMatchObject({
      type: 'error',
      message: `A map takes at most ${GRID_MAX_PER_MAP} grids.`
    })
  })

  it('shows the grid being placed where a click puts it, and nothing else', async () => {
    const { editor, objects } = editorOn([])
    editor.draft.type = 'host'
    editor.draft.host_name = 'web'
    await nextTick()
    editor.startPlacing()
    expect(editor.placingGridAt(120.4, 80.6)).toBeNull()

    editor.draft.type = 'grid'
    await nextTick()
    editor.startPlacing()
    const shown = editor.placingGridAt(120.4, 80.6)
    await editor.placeAt(120.4, 80.6)

    expect(shown).toMatchObject({ type: 'grid', x: objects()[0]!.x, y: objects()[0]!.y })
    expect(editor.placingGridAt(120.4, 80.6)).toBeNull()
  })

  it('refuses to place a grid on a map that has as many as it takes', async () => {
    const { editor, objects } = editorOn(fullOfGrids())

    editor.draft.type = 'grid'
    editor.startPlacing()
    expect(editor.placingGridAt(120, 80)).toBeNull()
    await editor.placeAt(120, 80)

    expect(objects()).toHaveLength(GRID_MAX_PER_MAP)
  })

  it('takes a pin back on undo', async () => {
    const { editor, services, objects } = editorOn([grid(), gridMember()])
    await editor.saveObjectPosition('auto:grid:g:web', 300, 200)

    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects().map((o) => o.id)).toEqual(['g'])
  })

  it('puts a deleted grid back on undo, where it was, with what was pinned out of it', async () => {
    const { editor, services, objects } = editorOn([
      makeObject({ id: 'core', type: 'host' }),
      grid(),
      gridMember(),
      makeObject({ id: 'pinned', type: 'host', host_name: 'db', grid_id: 'g' })
    ])

    editor.selectObject('g')
    await editor.deleteAllSelected()
    const toast = services.toasts.toasts.value.at(-1)!
    toast.action!.onClick()

    expect(toast.message).toBe('Deleted the grid of 1 host')
    expect(objects().map((o) => [o.id, o.grid_id])).toEqual([
      ['core', undefined],
      ['g', undefined],
      ['auto:grid:g:web', 'g'],
      ['pinned', 'g']
    ])
  })

  it('puts back every object deleted together', async () => {
    const { editor, services, objects } = editorOn([
      makeObject({ id: 'a', type: 'host' }),
      makeObject({ id: 'b', type: 'host' }),
      makeObject({ id: 'c', type: 'host' })
    ])

    editor.selectObjects(['a', 'c'])
    await editor.deleteAllSelected()
    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects().map((o) => o.id)).toEqual(['a', 'b', 'c'])
  })

  it('takes back an object just placed without offering to undo it', () => {
    const { editor, services, objects } = editorOn([makeObject({ id: 'a', type: 'host' })])

    editor.discardPlaced('a')

    expect(objects()).toEqual([])
    expect(services.toasts.toasts.value).toEqual([])
  })

  it('puts back what pointed at a deleted object though the map was loaded again', async () => {
    const { editor, services, objects } = editorOn([
      makeObject({ id: 'h', type: 'host' }),
      makeObject({ id: 'l', type: 'line', start_ref: 'h' })
    ])

    editor.selectObject('h')
    await editor.deleteAllSelected()
    const map = services.maps.currentMap.value!
    services.maps.currentMap.value = { ...map, objects: map.objects.map((o) => ({ ...o })) }
    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects().find((o) => o.id === 'l')!.start_ref).toBe('h')
  })

  it('keeps a deleted grid out on undo where the map took another meanwhile', async () => {
    const { editor, services, objects } = editorOn(fullOfGrids())

    editor.selectObject('g0')
    await editor.deleteAllSelected()
    objects().push(makeObject({ id: 'new', type: 'grid' }))
    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects().map((o) => o.id)).not.toContain('g0')
    expect(services.toasts.toasts.value.at(-1)!.message).toBe('A map takes at most 10 grids.')
  })

  it('leaves a deletion alone on undo once the map is no longer edited', async () => {
    const { editor, services, objects } = editorOn([makeObject({ id: 'a', type: 'host' })])

    editor.selectObject('a')
    await editor.deleteAllSelected()
    editor.toggleEditMode()
    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects()).toEqual([])
  })

  it('leaves a pin alone on undo once the map is no longer edited', async () => {
    const { editor, services, objects } = editorOn([grid(), gridMember()])
    await editor.saveObjectPosition('auto:grid:g:web', 300, 200)
    editor.toggleEditMode()

    services.toasts.toasts.value.at(-1)!.action!.onClick()

    expect(objects()).toHaveLength(2)
  })
})
