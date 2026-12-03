/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Getting a map on screen and keeping it live, across every way the operator
 * can arrive at one.
 *
 * The map view is reused rather than re-created when the map changes — a
 * rotation or a click on a map object swaps the name under the same
 * component — so everything here is keyed on the name rather than on
 * mount: fetch the configuration, open the state stream for it, arm the
 * rotation, and reset whatever the previous map left behind.
 */
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { onUnmounted, toRaw, watch } from 'vue'

import { isAutoObjectId, isAutoSourceHostId } from '@/maps/api/wire'
import { useMaps, useStates, useToast } from '@/maps/services/context'
import type { MapConfig, MapElement } from '@/maps/types/api'

/** What the daemon resolves an object by; layout and looks are left out. */
const RESOLVED_BY = [
  'type',
  'connection_id',
  'host_name',
  'service_description',
  'group_name',
  'map_name',
  'aggregation_id',
  'cmk_label_name',
  'cmk_label_value',
  'cmk_label_target',
  'object_types',
  'object_filter',
  'bundle_kind',
  'bundle_hosts',
  'bundle_precision',
  'expand_depth',
  'only_hard_states',
  'recognize_services',
  'exclude_members',
  'exclude_member_states',
  'line_object_type',
  'weathermap_metric',
  'weathermap_metric_out'
] as const satisfies readonly (keyof MapElement)[]

function loadPart(key: string): string {
  return key.slice(0, key.indexOf('\n'))
}

function resolvedBy(object: MapElement): string {
  const key: unknown[] = [object.id, ...RESOLVED_BY.map((field) => object[field])]
  if (object.bundle_kind === 'location') {
    // A location bundle also takes the hosts at its coordinates.
    key.push(object.lat, object.lng)
  }
  return JSON.stringify(key)
}

export function useMapLifecycle(source: {
  mapName: () => string
  /** Clear what belongs to the map being left — selection, edit state, drafts. */
  onMapChanged: () => void
  rotation: { stop: () => void; schedule: (map: MapConfig | null) => void }
  /** Whether the map is being edited here, which a version saved elsewhere does not interrupt. */
  editing: () => boolean
}): void {
  const { _t } = usei18n()
  const toast = useToast()
  const maps = useMaps()
  const states = useStates()

  function report(error: unknown, fallback: string): void {
    toast.error(error instanceof Error ? untranslated(error.message) : _t(fallback))
  }

  let openedMap: string | null = null
  // Hosts a load was already asked for: one the load does not return, or a
  // load that failed, is not asked for again on every change.
  let askedFor = new Set<string>()
  // Only the name: what loading reads and writes on the way must not load again.
  watch(
    source.mapName,
    (name, _previous, onCleanup) => {
      source.rotation.stop()
      source.onMapChanged()
      // The leaving map's states are not this one's, also while it loads or if it
      // cannot be loaded.
      if (name !== openedMap) {
        states.disconnect()
        openedMap = name
        askedFor = new Set()
      }

      // A slow fetch followed by a fast one would otherwise resume last and open
      // the stream for the map that is no longer on screen: everything read after
      // the await belongs to whichever map the store holds *now*.
      let superseded = false

      // Flush the leaving map's pending debounced save before the next map
      // replaces it. The save persists the map captured when it was scheduled,
      // so this can never write or drop the wrong one.
      onCleanup(() => {
        superseded = true
        maps.cancelShowSaved()
        void maps.flushSave()
      })

      // Connecting has to wait for the map's signature, so the async chain runs
      // in a voided call. It starts as soon as the signature is there, before
      // the map is rendered.
      void (async () => {
        // A holder: TypeScript would not see a plain variable set in the callback.
        const run: { connecting?: Promise<void> } = {}
        await maps.fetchMap(name, (signed) => {
          if (!superseded) {
            run.connecting = states.connectToMap(name, signed)
            // Awaited below; until then a failure must not count as unhandled.
            run.connecting.catch(() => undefined)
          }
        })
        if (superseded) {
          return
        }
        source.rotation.schedule(maps.currentMap.value)
        // A map that could not be loaded shows why, not a live connection.
        if (!run.connecting) {
          return
        }
        let registered = true
        try {
          await run.connecting
        } catch (error: unknown) {
          // A run another one took over from shares its connect, and so its
          // failure: only the current run tells.
          if (superseded) {
            return
          }
          // A failed connect — the daemon rejecting a stored configuration, a
          // transient outage — leaves the map reading "Offline".
          report(error, 'Live connection failed')
          registered = false
        }
        if (superseded) {
          return
        }
        // The daemon inflates the auto-source hosts from the config it was just
        // handed, so they can only be asked for after the connect registered it.
        maps.loadAutoObjects(name, registered).catch((error: unknown) => {
          report(error, 'Failed to load the automatically placed hosts')
        })
      })()
    },
    { immediate: true }
  )

  /**
   * The daemon resolves state for the object set it was handed when the stream
   * opened — the map configuration lives in the GUI, not in the daemon. So when
   * the operator adds, removes or rebinds an object — a dynamic group's filter included —
   * the updated map is registered again and gets state immediately instead of
   * only after a reload.
   *
   * Keyed on what is resolved, so moving or restyling an object does not
   * trigger a round trip, except moving a location bundle. The auto-source
   * hosts are left out: the daemon inflates those itself. Only who may edit
   * the map can change its objects, and every field watched costs memory on a
   * large map.
   */
  // Edits change the open map in place, loading a version replaces it; so the
  // key carries which map object it was read from.
  const loads = new WeakMap<MapConfig, number>()
  let loaded = 0
  function loadOf(map: MapConfig): number {
    const raw = toRaw(map)
    let load = loads.get(raw)
    if (load === undefined) {
      load = ++loaded
      loads.set(raw, load)
    }
    return load
  }

  watch(
    () => {
      const map = maps.currentMap.value
      if (!map || !maps.mayEdit(map.name)) {
        return undefined
      }
      const objects = map.objects
        .filter((object) => !isAutoObjectId(object.id))
        .map(resolvedBy)
        .join('\n')
      return `${loadOf(map)}\n${objects}`
    },
    (key, previous) => {
      // The initial load, the unload and another version are not edits.
      if (key === undefined || previous === undefined || loadPart(key) !== loadPart(previous)) {
        return
      }
      const current = maps.currentMap.value
      if (current) {
        states.reregister(current).catch((error: unknown) => {
          report(error, 'Live update failed')
        })
      }
    }
  )

  const stopFollowingSaves = states.onMapSaved((name, sig) => {
    if (!source.editing()) {
      maps.showSaved(name, sig)
    }
  })
  watch(source.editing, (editing) => {
    if (editing) {
      maps.cancelShowSaved()
    }
  })

  /**
   * The daemon looks for the auto-source hosts again on every tick, but the map
   * shows the ones it loaded. A host the stream brings that is not shown has
   * them loaded again, which also drops the ones gone since. A host that only
   * leaves the stream does not: a failed geo query or a dead site drops hosts
   * from the states, not from monitoring. A failed load is retried with the
   * next host the stream brings.
   */
  function followAutoSourceHosts(): void {
    const map = maps.currentMap.value
    const loaded = maps.autoObjects.value
    if (!map || (loaded !== 'loaded' && loaded !== 'failed')) {
      return
    }
    const shown = new Set(
      toRaw(map.objects)
        .map((object) => object.id)
        .filter(isAutoSourceHostId)
    )
    const added = Object.keys(toRaw(states.states.value)).filter(
      (id) => isAutoSourceHostId(id) && !shown.has(id) && !askedFor.has(id)
    )
    if (added.length === 0) {
      return
    }
    askedFor = new Set([...askedFor, ...added])
    maps.loadAutoObjects(map.name, true).catch((error: unknown) => {
      report(error, 'Failed to load the automatically placed hosts')
    })
  }
  // Reads the states' keys only, so a tick that just updates states does not run it.
  watch(
    [
      () => Object.keys(states.states.value).filter(isAutoSourceHostId).join('\n'),
      maps.autoObjects
    ],
    followAutoSourceHosts
  )

  const stopHandingOverSaves = maps.onSaved((name, signed, restored) => {
    states.registerSaved(name, signed, { restored }).catch((error: unknown) => {
      report(error, 'Live update failed')
    })
  })

  onUnmounted(() => {
    // Leaving inside the debounce window must not drop the last change.
    stopFollowingSaves()
    void maps.flushSave().finally(stopHandingOverSaves)
    states.disconnect()
  })
}
