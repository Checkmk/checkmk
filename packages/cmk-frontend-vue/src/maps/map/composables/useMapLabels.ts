/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
/**
 * The label visibility and template of the open map, else the global ones.
 *
 * Unlike the global label defaults, which only seed new objects, they act on
 * every placed object: the visibility overriding each object's own setting, the
 * template for each object without a label text of its own.
 */
import { type ComputedRef, type InjectionKey, computed, inject, provide } from 'vue'

import type { GlobalSettings, LabelVisibility, MapConfig, MapElement } from '@/maps/types/api'
import { VISUAL_ONLY_TYPES } from '@/maps/utils/naming'

export interface MapLabels {
  visibility: LabelVisibility | null
  template: string | null
}

const NONE = computed<MapLabels>(() => ({ visibility: null, template: null }))

const MAP_LABELS: InjectionKey<ComputedRef<MapLabels>> = Symbol('mapLabels')

export function mapLabels(
  map: Pick<MapConfig, 'label_visibility' | 'label_template'> | null,
  settings: Pick<GlobalSettings, 'label_visibility' | 'label_template'>
): MapLabels {
  return {
    visibility: map?.label_visibility ?? settings.label_visibility ?? null,
    template: map?.label_template || settings.label_template || null
  }
}

export function provideMapLabels(labels: ComputedRef<MapLabels>): void {
  provide(MAP_LABELS, labels)
}

/** The open map's label settings, or none where there is no map view. */
export function useMapLabels(): ComputedRef<MapLabels> {
  return inject(MAP_LABELS, NONE)
}

/** Whether an object shows a state; only such an object follows the map's label settings. */
function showsState(object: MapElement): boolean {
  switch (object.type) {
    case 'line':
      return !!(object.line_object_type || object.host_name)
    case 'graph':
      return !!object.host_name
    default:
      return !VISUAL_ONLY_TYPES.includes(object.type)
  }
}

/**
 * Whether an object's label shows: as the map or the global setting says, else
 * as the object says. ``fallback`` stands for an object that says nothing.
 */
export function labelShown(object: MapElement, labels: MapLabels, fallback = false): boolean {
  return labels.visibility === null || !showsState(object)
    ? (object.label?.show ?? fallback)
    : labels.visibility === 'always'
}

/** The label template an object without a label text of its own is captioned with. */
export function labelTemplate(object: MapElement, labels: MapLabels): string | null {
  return showsState(object) ? labels.template : null
}
