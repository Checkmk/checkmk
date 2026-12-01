<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
One placed object on a geo map: the focusable box inside the Leaflet marker,
with the object's own presentation inside it.

The counterpart of ``MapCanvasObject`` on a static map, and deliberately as thin
as that one: an object looks the same wherever it is placed, so what it shows is
``MapElement``'s business. Only the placement differs — Leaflet positions the
marker this box lives in, which is why the box carries no coordinates of its own.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { useTemplateRef } from 'vue'

import type { HoverAnchorRect } from '@/maps/map/composables/useObjectHoverMenu'
import type { Centering } from '@/maps/map/composables/useObjectResize'
import MapElement from '@/maps/map/elements/MapElement.vue'
import { textOffsetStyle } from '@/maps/map/elements/textOffset'
import { sizesItself } from '@/maps/map/geo/geo'
import type { MapElement as MapObject, ObjectState } from '@/maps/types/api'
import { anchorRectOf } from '@/maps/utils/anchorRect'
import { objectAriaLabel } from '@/maps/utils/objectAria'
import { dimmedStyle } from '@/maps/utils/objectFilter'

const { _t } = usei18n()

defineProps<{
  object: MapObject
  state: ObjectState | undefined
  iconSize: number
  selected: boolean
  editMode: boolean
  /** Live size while the operator is dragging this object's resize grip. */
  resizeOverride?: { width: number; height: number } | undefined
  connectionId?: string | undefined
  /** Search or the problems-only toggle is on and this object does not match. */
  dimmed: boolean
  /** The settings preview is not interactive. */
  preview: boolean
  tabStop: boolean
  /** Where it is centered on the coordinate rather than hung from it by its top-left corner. */
  centering: Centering
}>()

const emit = defineEmits<{
  activate: [event?: MouseEvent]
  'double-click': [event: MouseEvent]
  'context-menu': [event: MouseEvent]
  hover: [event: MouseEvent, anchor: HoverAnchorRect | null]
  'hover-leave': []
  'resize-start': [event: PointerEvent]
  'subtree-enter': [object: MapObject, state: ObjectState, event: MouseEvent]
  'subtree-leave': []
}>()

/** The marker's own box, so the hover card anchors on what was hovered. */
const root = useTemplateRef<HTMLElement>('root')

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' && event.key !== ' ') {
    return
  }
  event.preventDefault()
  emit('activate')
}

/**
 * Leaflet drags the marker off its own ``mousedown``, so the resize grip has to
 * keep that one press to itself: ``pointerdown`` comes first, which is where the
 * grip is claimed, and the ``mousedown`` that follows for the same press is
 * stopped where it lands, before it reaches the marker.
 */
function onResizeStart(event: PointerEvent): void {
  ;(event.target as HTMLElement | null)?.addEventListener(
    'mousedown',
    (mouse: Event) => mouse.stopPropagation(),
    { once: true }
  )
  emit('resize-start', event)
}
</script>

<template>
  <div
    ref="root"
    class="maps-geo-map-marker"
    :class="{
      'maps-geo-map-marker--selected': selected,
      'maps-geo-map-marker--own-size': sizesItself(object),
      'maps-geo-map-marker--centered-x': centering.x,
      'maps-geo-map-marker--centered-y': centering.y
    }"
    :style="{ ...dimmedStyle(dimmed), ...textOffsetStyle(object) }"
    :data-object-id="object.id"
    :tabindex="!preview && tabStop ? 0 : -1"
    role="button"
    :aria-label="objectAriaLabel(_t, object, state?.state, state?.stale)"
    @click.stop="emit('activate', $event)"
    @dblclick.stop="emit('double-click', $event)"
    @contextmenu.prevent.stop="emit('context-menu', $event)"
    @keydown="onKeydown"
    @dragstart.prevent
  >
    <!-- No ``render-mode``: the NagVis-compatible renderer draws for an imported
         static map. A geo map migrated from NagVis only keeps where NagVis placed its
         objects. -->
    <MapElement
      :object="object"
      :state="state"
      :icon-size="iconSize"
      :selected="selected"
      :edit-mode="editMode"
      :resize-override="resizeOverride"
      :connection-id="connectionId"
      @hover="emit('hover', $event, anchorRectOf(root))"
      @hover-leave="emit('hover-leave')"
      @graph-resize-start="onResizeStart"
      @subtree-enter="(node, nodeState, event) => emit('subtree-enter', node, nodeState, event)"
      @subtree-leave="emit('subtree-leave')"
    />
  </div>
</template>

<style scoped>
/* Leaflet leaves the marker of a text without a size, and the pane it sits in
   has none either, so the box would break its text at every space. */
.maps-geo-map-marker--own-size {
  width: max-content;
}

/* Leaflet has no size of a text box to anchor it by, so it is centered by the box
   as drawn. */
.maps-geo-map-marker--centered-x {
  transform: translateX(-50%);
}

.maps-geo-map-marker--centered-y {
  transform: translateY(-50%);
}

.maps-geo-map-marker--centered-x.maps-geo-map-marker--centered-y {
  transform: translate(-50%, -50%);
}

.maps-geo-map-marker:focus-visible {
  outline: revert;
  outline-offset: 2px;
}

/* The static map's dashed selection outline, on a plate of the map's overlay
   colour reaching out to it: map tiles of any colour, and their place names,
   would otherwise show between the marker and the dashes. */
.maps-geo-map-marker--selected {
  border-radius: var(--border-radius);
  outline: 2px dashed var(--interactive-accent);
  outline-offset: 4px;
  background: var(--maps-map-view-overlay-bg);
  box-shadow: 0 0 0 4px var(--maps-map-view-overlay-bg);
}
</style>
