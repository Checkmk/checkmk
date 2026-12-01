/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * Where each object sits on a static map, and how the search dims the rest.
 *
 * Objects are placed as a percentage of the coordinate space rather than in
 * pixels: combined with a background stretched to the same box, an object then
 * stays on the same spot of the picture however the canvas is scaled to fit its
 * pane.
 */
import { type ComputedRef, computed } from 'vue'

import { textOffsetStyle } from '@/maps/map/elements/textOffset'
import type { MapConfig, MapElement, ObjectState } from '@/maps/types/api'
import {
  type LivestatusMatcher,
  dimmedStyle,
  objectMatchesTerms,
  parseFilterTerms,
  problemObjects
} from '@/maps/utils/objectFilter'
import { sameValues, stableRecords } from '@/maps/utils/stableRecords'

/** Stacking order of the object under the pointer, above everything placed. */
const DRAGGED_Z = 100
/**
 * Stacking order of a search match: above the objects it has to stand out
 * from, but below the hover card and context menu so it keeps taking clicks
 * while a filter is on.
 */
const MATCH_Z = 48
/**
 * Least stacking order of the grid selected in the editor: above its objects,
 * which share its own, where the last one's label would otherwise cover the
 * grip on its frame.
 */
const SELECTED_GRID_Z = 49

type Style = Record<string, string | number | undefined>

/** One SVG layer of lines, drawn at a single stacking order. */
export interface LineLayer {
  z: number
  lines: MapElement[]
}

export interface CanvasLayout {
  /** Objects drawn as HTML, in configuration order. */
  placedObjects: ComputedRef<MapElement[]>
  /** Lines grouped so they interleave with the objects by stacking order. */
  lineLayers: ComputedRef<LineLayer[]>
  /** Whether a search is narrowing the map. */
  filtering: ComputedRef<boolean>
  matches: (object: MapElement) => boolean
  objectStyle: (object: MapElement) => Style
  lineStyle: (line: MapElement) => Style
}

export function useCanvasLayout(source: {
  config: () => MapConfig
  states: () => Record<string, ObjectState>
  width: () => number
  height: () => number
  filterNeedle: () => string | undefined
  /** What Livestatus matched for the label, tag and group terms of the search. */
  livestatus: LivestatusMatcher
  problemsOnly: () => boolean | undefined
  editMode: () => boolean
  /** The NagVis-compatible renderer, which anchors top-left, not centred. */
  classic: () => boolean
  draggingId: () => string | null
  dragPositions: () => Record<string, { x: number; y: number }>
  isSelected: (id: string) => boolean
}): CanvasLayout {
  /**
   * An object with no explicit stacking order takes the map's default — the
   * NagVis-style global — falling back to 1 for maps saved before that existed.
   */
  function resolveZ(object: MapElement): number {
    return object.z ?? source.config().default_z ?? 1
  }

  // "Only problems" means what it says; the editor still shows everything. Left
  // out rather than hidden, so keyboard focus cannot land on what is not shown.
  // The same list while the same objects are shown: a state update would
  // otherwise redraw the canvas even where no object comes or goes.
  const shownObjects = computed((previous?: MapElement[]) => {
    const objects = source.config().objects
    const shown = source.editMode()
      ? objects
      : problemObjects(objects, source.problemsOnly(), source.states())
    if (shown === objects) {
      return objects
    }
    return previous !== undefined && sameValues(previous, shown) ? previous : shown
  })

  // Outside the editor only a grid's members stand for it.
  const placedObjects = computed(() =>
    shownObjects.value.filter(
      (object) => object.type !== 'line' && (object.type !== 'grid' || source.editMode())
    )
  )

  const lineLayers = computed((): LineLayer[] => {
    const byZ = new Map<number, MapElement[]>()
    for (const object of shownObjects.value) {
      if (object.type !== 'line') {
        continue
      }
      const z = resolveZ(object)
      const bucket = byZ.get(z)
      if (bucket) {
        bucket.push(object)
      } else {
        byZ.set(z, [object])
      }
    }
    return [...byZ.entries()].sort(([a], [b]) => a - b).map(([z, lines]) => ({ z, lines }))
  })

  const filtering = computed(() => (source.filterNeedle() ?? '').trim() !== '')

  // Parsed once per needle rather than once per object.
  const terms = computed(() => parseFilterTerms(source.filterNeedle() ?? ''))

  function matches(object: MapElement): boolean {
    return objectMatchesTerms(object, terms.value, source.livestatus)
  }

  /** What the search leaves out fades rather than vanishing, so the map's
   *  shape stays readable and the operator keeps their bearings. */
  function dimming(object: MapElement): Record<string, string | undefined> {
    return {
      ...dimmedStyle(!matches(object)),
      transition: 'opacity 120ms ease, filter 120ms ease'
    }
  }

  function cursorFor(object: MapElement): string {
    if (source.editMode()) {
      return source.draggingId() === object.id ? 'grabbing' : 'grab'
    }
    return source.config().click_action !== 'none' ? 'pointer' : 'default'
  }

  // So redrawing the canvas does not redraw every object.
  const stableStyle = stableRecords<MapElement, Style>()

  function objectStyle(object: MapElement): Style {
    return stableStyle(object, freshStyle(object))
  }

  function freshStyle(object: MapElement): Style {
    const position = source.dragPositions()[object.id] ?? { x: object.x, y: object.y }
    const width = source.width() || 1
    const height = source.height() || 1
    const z =
      source.draggingId() === object.id
        ? DRAGGED_Z
        : object.type === 'grid' && source.editMode() && source.isSelected(object.id)
          ? Math.max(SELECTED_GRID_Z, resolveZ(object) + 1)
          : filtering.value && matches(object)
            ? MATCH_Z
            : resolveZ(object)
    return {
      left: `${(position.x / width) * 100}%`,
      top: `${(position.y / height) * 100}%`,
      transform: source.classic() ? 'none' : 'translate(-50%, -50%)',
      ...textOffsetStyle(object),
      cursor: cursorFor(object),
      zIndex: z,
      ...dimming(object)
    }
  }

  function lineStyle(line: MapElement): Style {
    // The layer above is click-through so empty areas do not block the objects
    // below; the painted line has to take its own clicks back.
    return { pointerEvents: 'auto', ...dimming(line) }
  }

  return { placedObjects, lineLayers, filtering, matches, objectStyle, lineStyle }
}
