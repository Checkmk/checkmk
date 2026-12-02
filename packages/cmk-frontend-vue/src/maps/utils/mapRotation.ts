/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { MapRead } from '@/maps/types/api'
import { inListOrder } from '@/maps/utils/mapVisibility'

/** The maps of the rotation pool, in the order the map list shows them to this user. */
export function rotationTurns(
  maps: readonly MapRead[],
  currentUserId: string | undefined,
  rotation: string
): MapRead[] {
  return inListOrder(maps, currentUserId)
    .map(({ map }) => map)
    .filter((map) => map.rotation_pools.includes(rotation))
}
