/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { type MockInstance, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { type Ref, ref } from 'vue'

import { useMapRotation } from '@/maps/map/composables/useMapRotation'
import type { MapRead } from '@/maps/types/api'

import { fakeMapsServices, mountWithServices } from '../../support/services'

function map(name: string, rotationInterval: number, pools: string[] = ['noc']): MapRead {
  return {
    name,
    alias: name,
    rotation_interval: rotationInterval,
    rotation_pools: pools,
    sort_order: 0
  } as MapRead
}

let services: ReturnType<typeof fakeMapsServices>
let store: { maps: { value: MapRead[] }; list: MockInstance }
let moveOn: MockInstance

/** The maps listed, as the store holds them and as the server lists them anew. */
function listMaps(maps: MapRead[]): void {
  store.maps.value = maps
  store.list.mockResolvedValue(maps)
}

// The composable registers lifecycle hooks, so it must run inside a component
// setup; the harness provides the app's services and hands back the returned API.
function mountRotation(mapName: Ref<string>, editMode: Ref<boolean> = ref(false)) {
  const { result: api, unmount } = mountWithServices(services, () =>
    useMapRotation(mapName, editMode)
  )
  return { api, unmount }
}

beforeEach(() => {
  vi.useFakeTimers()
  services = fakeMapsServices()
  store = { maps: services.maps.maps, list: vi.mocked(services.apis.mapConfig.list) }
  moveOn = vi.spyOn(services.nav, 'replace').mockImplementation(() => {})
  // Maps rotate only within a pool, as opened at its address.
  services.nav.state.rotation = 'noc'
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useMapRotation — rotation', () => {
  it('counts down once per second and navigates to the next rotating map', async () => {
    listMaps([map('a', 3), map('b', 5), map('elsewhere', 3, [])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 3))
    expect(api.rotationCountdown.value).toBe(3)

    await vi.advanceTimersByTimeAsync(2000)
    expect(api.rotationCountdown.value).toBe(1)
    expect(moveOn).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
    expect(api.rotationCountdown.value).toBe(0)
  })

  it('moves on only within the rotation pool the map was opened in', async () => {
    listMaps([map('a', 3, ['noc']), map('b', 3, ['lobby']), map('c', 3, ['noc'])])
    services.nav.state.kiosk = true
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1, ['noc']))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'c', kiosk: true, rotation: 'noc' })
  })

  it('takes a map that only sits in the pool along, as NagVis does', async () => {
    listMaps([map('a', 0, ['noc']), map('b', 0, ['noc']), map('c', 30, [])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1, ['noc']))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
  })

  it('goes in the order of the map list', async () => {
    await services.auth.init()
    listMaps([
      { ...map('a', 3), owner: 'cmkadmin', sort_order: 2 },
      { ...map('b', 3), owner: 'cmkadmin', sort_order: 0 },
      { ...map('c', 3), owner: 'cmkadmin', sort_order: 1 }
    ])
    const { api } = mountRotation(ref('b'))
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'c', kiosk: false, rotation: 'noc' })
  })

  it('rotates nothing outside a pool, a map with its own interval included', async () => {
    services.nav.state.rotation = null
    listMaps([map('a', 3, []), map('b', 3, [])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 3, []))
    expect(api.rotationCountdown.value).toBe(0)
    await vi.advanceTimersByTimeAsync(10_000)
    expect(moveOn).not.toHaveBeenCalled()
  })

  it('wraps from the last rotating map back to the first', async () => {
    listMaps([map('a', 3), map('b', 3)])
    const { api } = mountRotation(ref('b'))
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'a', kiosk: false, rotation: 'noc' })
  })

  it('reads the list anew for each round, so a wall shows maps added since', async () => {
    store.maps.value = [map('a', 3), map('b', 3)]
    store.list.mockResolvedValue([map('a', 3), map('b', 3), map('c', 3)])
    const { api } = mountRotation(ref('b'))
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'c', kiosk: false, rotation: 'noc' })
  })

  it('goes on with the list read before when it cannot be read anew', async () => {
    store.maps.value = [map('a', 3), map('b', 3)]
    store.list.mockRejectedValue(new Error('down'))
    const { api } = mountRotation(ref('b'))
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'a', kiosk: false, rotation: 'noc' })
  })

  it('fetches maps on demand when the store is empty', async () => {
    store.list.mockResolvedValueOnce([map('a', 3), map('b', 3)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(store.list).toHaveBeenCalledOnce()
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
  })

  it('reads the list once per step when it cannot be read', async () => {
    store.list.mockRejectedValue(new Error('down'))
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1, ['noc']))
    await vi.advanceTimersByTimeAsync(1000)
    expect(store.list).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.list).toHaveBeenCalledTimes(2)
  })

  it('does not moveOn when fewer than two maps rotate', async () => {
    listMaps([map('a', 3), map('elsewhere', 3, [])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).not.toHaveBeenCalled()
  })

  it('keeps the interval of the one map in a pool from round to round', async () => {
    listMaps([map('a', 5), map('elsewhere', 3, [])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 5))
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.rotationCountdown.value).toBe(5)
  })
})

describe('useMapRotation — pause and edit mode', () => {
  it('freezes the countdown while paused and resumes after unpausing', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 2))

    api.toggleRotationPause()
    expect(api.rotationPaused.value).toBe(true)
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.rotationCountdown.value).toBe(2)
    expect(moveOn).not.toHaveBeenCalled()

    api.toggleRotationPause()
    await vi.advanceTimersByTimeAsync(2000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
  })

  it('does not start rotating while in edit mode', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const { api } = mountRotation(ref('a'), ref(true))
    api.scheduleRotation(map('a', 2))
    expect(api.rotationCountdown.value).toBe(0)
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()
  })

  it('suspends a running countdown when edit mode is entered', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const editMode = ref(false)
    const { api } = mountRotation(ref('a'), editMode)
    api.scheduleRotation(map('a', 2))

    editMode.value = true
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()

    editMode.value = false
    expect(api.rotationCountdown.value).toBe(2)
    await vi.advanceTimersByTimeAsync(2000)
    expect(moveOn).toHaveBeenCalled()
  })

  it('shows no countdown while the map is edited', () => {
    listMaps([map('a', 2), map('b', 2)])
    const editMode = ref(false)
    const { api } = mountRotation(ref('a'), editMode)
    api.scheduleRotation(map('a', 2))

    editMode.value = true
    expect(api.rotationCountdown.value).toBe(0)
  })
})

describe('useMapRotation — teardown', () => {
  it('stopRotation cancels the pending navigation and resets the countdown', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 2))
    api.stopRotation()
    expect(api.rotationCountdown.value).toBe(0)
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()
  })

  it('rescheduling replaces the previous timer instead of stacking it', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 2))
    await vi.advanceTimersByTimeAsync(1000)
    api.scheduleRotation(map('a', 5))
    expect(api.rotationCountdown.value).toBe(5)

    // Were the old timer still alive, navigation would fire after 1 more second.
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(4000)
    expect(moveOn).toHaveBeenCalledOnce()
  })

  it('clears the timer on unmount', async () => {
    listMaps([map('a', 2), map('b', 2)])
    const { api, unmount } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 2))
    unmount()
    expect(api.rotationCountdown.value).toBe(0)
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()
  })
})

describe('useMapRotation — interval', () => {
  it('shows a map for its own interval in a pool', () => {
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 30, ['noc']))
    expect(api.rotationCountdown.value).toBe(30)
  })

  it("shows a map that only sits in the pool for the pool's interval", () => {
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 0, ['noc']))
    expect(api.rotationCountdown.value).toBe(60)
  })

  it('leaves a pool map alone when it was opened outside the pool', () => {
    services.nav.state.rotation = null
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 0, ['noc']))
    expect(api.rotationCountdown.value).toBe(0)
  })

  it('leaves a pool map with its own interval alone when it was opened outside the pool', () => {
    services.nav.state.rotation = null
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 30, ['noc']))
    expect(api.rotationCountdown.value).toBe(0)
  })

  it('moves on from a map in a pool it takes no part in after its own interval', () => {
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 30, ['lobby']))
    expect(api.rotationCountdown.value).toBe(30)
  })

  it("moves on from a map in a pool it takes no part in by the pool's interval", () => {
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 0, ['lobby']))
    expect(api.rotationCountdown.value).toBe(60)
  })

  it('starts no countdown for an unknown map outside a pool', async () => {
    services.nav.state.rotation = null
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(null)
    await vi.advanceTimersByTimeAsync(0)
    expect(api.rotationCountdown.value).toBe(0)
  })

  it('moves on from a map that could not be loaded by its listed interval', async () => {
    listMaps([map('a', 3)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(null)
    await vi.advanceTimersByTimeAsync(0)
    expect(api.rotationCountdown.value).toBe(3)
  })

  it('looks up a map that could not be loaded in a list fetched for it', async () => {
    store.list.mockResolvedValueOnce([map('a', 3)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(null)
    await vi.advanceTimersByTimeAsync(0)
    expect(api.rotationCountdown.value).toBe(3)
  })

  it("moves on from an unlisted map in a pool by the pool's interval", async () => {
    const { api } = mountRotation(ref('gone'))
    api.scheduleRotation(null)
    await vi.advanceTimersByTimeAsync(0)
    expect(api.rotationCountdown.value).toBe(60)
  })

  it('moves on from a map gone from its pool to the one map left in it', async () => {
    listMaps([map('b', 0, ['noc'])])
    const { api } = mountRotation(ref('gone'))
    api.scheduleRotation(null)
    await vi.advanceTimersByTimeAsync(60_000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
  })

  it('keeps a wall alone in its pool looking for a map added to the pool', async () => {
    listMaps([map('a', 0, ['noc'])])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(map('a', 1, ['noc']))
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).not.toHaveBeenCalled()
    expect(api.rotationCountdown.value).toBe(60)

    store.list.mockResolvedValue([map('a', 0, ['noc']), map('b', 0, ['noc'])])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'b', kiosk: false, rotation: 'noc' })
  })

  it('does not move on when stopped while the list is read anew', async () => {
    listMaps([map('a', 3), map('b', 3)])
    let answer: (maps: MapRead[]) => void = () => {}
    store.list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { api } = mountRotation(ref('b'))
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    api.stopRotation()
    answer([map('a', 3), map('b', 3)])
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()
  })

  it('moves on only after an edit begun while the list is read anew', async () => {
    listMaps([map('a', 3), map('b', 3)])
    let answer: (maps: MapRead[]) => void = () => {}
    store.list.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const editMode = ref(false)
    const { api } = mountRotation(ref('b'), editMode)
    api.scheduleRotation(map('b', 1))
    await vi.advanceTimersByTimeAsync(1000)
    editMode.value = true
    answer([map('a', 3), map('b', 3)])
    await vi.advanceTimersByTimeAsync(5000)
    expect(moveOn).not.toHaveBeenCalled()

    editMode.value = false
    await vi.advanceTimersByTimeAsync(1000)
    expect(moveOn).toHaveBeenCalledWith({ view: 'map', name: 'a', kiosk: false, rotation: 'noc' })
  })

  it('starts no countdown that a stop overtook while the list loaded', async () => {
    store.list.mockResolvedValueOnce([map('a', 3)])
    const { api } = mountRotation(ref('a'))
    api.scheduleRotation(null)
    api.stopRotation()
    await vi.advanceTimersByTimeAsync(0)
    expect(api.rotationCountdown.value).toBe(0)
  })
})
