/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { type Ref, computed, onUnmounted, ref } from 'vue'

import { useAuth, useMaps, useNavigation } from '@/maps/services/context'
import type { MapRead } from '@/maps/types/api'
import { rotationTurns } from '@/maps/utils/mapRotation'

/**
 * NagVis rotates a pool at its refresh interval unless the pool sets one; the
 * settings name it by ``POOL_INTERVAL`` in ``cmk.maps.shared.validators``.
 */
const POOL_INTERVAL = 60

type RotatingMap = Pick<MapRead, 'rotation_interval'>

/**
 * How long a map stays up in a rotation pool: its own interval, or the pool's
 * for a map without one. Every map moves on, also one that could not be loaded
 * or is not, or no longer, in the pool: a pool's wall must not stop.
 */
function rotationIntervalOf(map: RotatingMap | undefined): number {
  return map && map.rotation_interval > 0 ? map.rotation_interval : POOL_INTERVAL
}

/**
 * Auto-rotation: counts down once per second and navigates to the next map
 * when it reaches zero, in the order of the map list. Only a map opened in a
 * rotation pool (``?rotation=<pool>``) rotates, among the maps of that pool, as
 * in a NagVis rotation.
 * Pausing freezes the countdown; edit mode suspends rotation entirely.
 *
 * The countdown timer is cleared automatically on unmount.
 */
export function useMapRotation(mapName: Ref<string>, editMode: Ref<boolean>) {
  const nav = useNavigation()
  const mapsStore = useMaps()
  const auth = useAuth()

  let rotationTimer: ReturnType<typeof setInterval> | null = null
  const rotationCountdown = ref(0)
  const rotationPaused = ref(false)

  // A later stop or schedule owns the countdown, also over a list still loading.
  let scheduled = 0

  function stopRotation(): void {
    scheduled++
    if (rotationTimer !== null) {
      clearInterval(rotationTimer)
      rotationTimer = null
    }
    rotationCountdown.value = 0
  }

  async function listedMaps(): Promise<MapRead[]> {
    try {
      return await mapsStore.ensureMaps()
    } catch {
      return []
    }
  }

  /** The list read anew; one that fails to load leaves the one read before. */
  async function reloadedMaps(): Promise<MapRead[]> {
    try {
      return await mapsStore.reloadMaps()
    } catch {
      return mapsStore.maps.value
    }
  }

  async function goToNextMap(): Promise<void> {
    const run = scheduled
    const rotation = nav.state.rotation
    if (!rotation) {
      return
    }
    const userId = auth.user.value?.user_id
    const position = (maps: readonly MapRead[]) => {
      const turns = rotationTurns(maps, userId, rotation)
      return { turns, idx: turns.findIndex((b) => b.name === mapName.value) }
    }
    let at = position(mapsStore.maps.value)
    if (at.idx === -1 || at.idx === at.turns.length - 1) {
      // A new round: maps added, removed or reordered since reach the wall here.
      at = position(await reloadedMaps())
    }
    if (run !== scheduled) {
      return
    }
    if (rotationPaused.value || editMode.value) {
      // Paused or edited while the list loaded: move on once that ends.
      runCountdown(1)
      return
    }
    const next = at.turns[(at.idx + 1) % at.turns.length]
    if (!next || next.name === mapName.value) {
      // Nothing to move on to yet: look again, as a pool's wall must not stop.
      startCountdown(rotationIntervalOf(at.turns[at.idx]))
      return
    }
    // A wall stays a wall: the next map opens as this one was opened, in its
    // place, so going back leaves the wall instead of stepping through it.
    nav.replace({ view: 'map', name: next.name, kiosk: nav.state.kiosk, rotation })
  }

  /** Start the countdown for the map now on screen; ``null`` for one that could not be loaded. */
  function scheduleRotation(map: RotatingMap | null): void {
    stopRotation()
    rotationPaused.value = false
    if (!nav.state.rotation) {
      return
    }
    if (map) {
      startCountdown(rotationIntervalOf(map))
      return
    }
    // A map that could not be loaded goes by its listed interval; a wall opened
    // on one has no list yet.
    const run = scheduled
    void listedMaps().then((maps) => {
      if (run === scheduled) {
        const listed = maps.find((b) => b.name === mapName.value)
        startCountdown(rotationIntervalOf(listed))
      }
    })
  }

  function startCountdown(intervalSeconds: number): void {
    if (editMode.value) {
      return
    }
    runCountdown(intervalSeconds)
  }

  function runCountdown(intervalSeconds: number): void {
    rotationCountdown.value = intervalSeconds
    rotationTimer = setInterval(() => {
      if (rotationPaused.value || editMode.value) {
        return
      }
      rotationCountdown.value--
      if (rotationCountdown.value <= 0) {
        stopRotation()
        void goToNextMap()
      }
    }, 1000)
  }

  function toggleRotationPause(): void {
    rotationPaused.value = !rotationPaused.value
  }

  onUnmounted(stopRotation)

  // The rotation stands while the map is edited, so it shows no countdown.
  const shownCountdown = computed(() => (editMode.value ? 0 : rotationCountdown.value))

  return {
    rotationCountdown: shownCountdown,
    rotationPaused,
    stopRotation,
    scheduleRotation,
    toggleRotationPause
  }
}
