/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import type { MapRead } from '@/maps/types/api'
import { rotationTurns } from '@/maps/utils/mapRotation'

function map(name: string, fields: Partial<MapRead> = {}): MapRead {
  return {
    name,
    owner: 'cmkadmin',
    is_builtin: false,
    sort_order: 0,
    rotation_interval: 0,
    rotation_pools: [],
    ...fields
  } as MapRead
}

function names(maps: MapRead[]): string[] {
  return maps.map((m) => m.name)
}

describe('rotationTurns', () => {
  it('takes the maps of the pool in the order of the map list', () => {
    const maps = [
      map('a', { rotation_pools: ['noc'], sort_order: 2 }),
      map('b', { rotation_pools: ['noc'], sort_order: 0 }),
      map('c', { rotation_pools: ['ops'], sort_order: 1 })
    ]
    expect(names(rotationTurns(maps, 'cmkadmin', 'noc'))).toEqual(['b', 'a'])
  })

  it('takes the maps of a pool as the map list shows them to the user', () => {
    const maps = [
      map('theirs', { owner: 'alice', rotation_pools: ['noc'], sort_order: 0 }),
      map('mine', { rotation_pools: ['noc'], sort_order: 5 })
    ]
    expect(names(rotationTurns(maps, 'cmkadmin', 'noc'))).toEqual(['mine', 'theirs'])
    expect(names(rotationTurns(maps, 'alice', 'noc'))).toEqual(['theirs', 'mine'])
  })

  it("takes other users' maps of a pool owner by owner, as each dragged them", () => {
    const maps = [
      map('a', { owner: 'bob', rotation_pools: ['noc'], sort_order: 0 }),
      map('b', { owner: 'alice', rotation_pools: ['noc'], sort_order: 1 }),
      map('c', { owner: 'alice', rotation_pools: ['noc'], sort_order: 0 })
    ]
    expect(names(rotationTurns(maps, 'wall', 'noc'))).toEqual(['c', 'b', 'a'])
  })
})
