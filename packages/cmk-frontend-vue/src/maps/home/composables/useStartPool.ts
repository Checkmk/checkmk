/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { useAuth, useMaps, useNavigation } from '@/maps/services/context'
import { rotationTurns } from '@/maps/utils/mapRotation'

/**
 * Starts a rotation pool from the map list: opens the pool's first map from the
 * list at hand, a page load sooner than the pool's address, which opens it the
 * same way.
 */
export function useStartPool(): (pool: string) => void {
  const auth = useAuth()
  const maps = useMaps()
  const nav = useNavigation()
  return (pool) => {
    const [first] = rotationTurns(maps.maps.value, auth.user.value?.user_id, pool)
    nav.navigate(
      first ? { view: 'map', name: first.name, rotation: pool } : { view: 'home', rotation: pool }
    )
  }
}
