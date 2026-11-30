<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The drawing surface of a static map: a background picture with objects placed on
it and lines drawn between them.

Everything with substance to it lives in a composable — how large the coordinate
space is, how it maps to the screen, and the four pointer gestures the surface
supports. What is left here is the dispatch: a press goes to whichever gesture
claims it, and each gesture is asked in the order that resolves the ambiguities
between them.
-->
<script setup lang="ts">
import usei18n from 'cmk-ui-library/lib/i18n'
import { computed, provide, ref, useTemplateRef, watch, watchEffect } from 'vue'

import ContextMenu from '@/maps/map/components/ContextMenu.vue'
import HoverMenu from '@/maps/map/components/HoverMenu.vue'
import MapMarqueeBox from '@/maps/map/components/MapMarqueeBox.vue'
import MapZoomResetPill from '@/maps/map/components/MapZoomResetPill.vue'
import { useMapMotion } from '@/maps/map/composables/useMapMotion'
import { useMapObjectMenus } from '@/maps/map/composables/useMapObjectMenus'
import type { HoverAnchorRect } from '@/maps/map/composables/useObjectHoverMenu'
import { useObjectResize } from '@/maps/map/composables/useObjectResize'
import { useRovingFocus } from '@/maps/map/composables/useRovingFocus'
import { useSearchMatches } from '@/maps/map/composables/useSearchMatches'
import { providePulseCount } from '@/maps/map/elements/composables/pulseCount'
import { objectIconSize } from '@/maps/map/objectIconSize'
import { backgroundLayout, isCentered, spaceFillingPane } from '@/maps/map/static/canvasSpace'
import { useCanvasBackground } from '@/maps/map/static/composables/useCanvasBackground'
import { useCanvasExtents } from '@/maps/map/static/composables/useCanvasExtents'
import { useCanvasLayout } from '@/maps/map/static/composables/useCanvasLayout'
import { useCanvasLineAnchors } from '@/maps/map/static/composables/useCanvasLineAnchors'
import { useCanvasMarqueeSelect } from '@/maps/map/static/composables/useCanvasMarqueeSelect'
import { useCanvasObjectDrag } from '@/maps/map/static/composables/useCanvasObjectDrag'
import { useCanvasPan } from '@/maps/map/static/composables/useCanvasPan'
import { CANVAS_SCALE, useCanvasViewport } from '@/maps/map/static/composables/useCanvasViewport'
import { useGridResize } from '@/maps/map/static/composables/useGridResize'
import { useGridReveal } from '@/maps/map/static/composables/useGridReveal'
import { editTargetOf, gridLabelWidths, memberLabelWidth } from '@/maps/map/static/gridMembers'
import { useSettings } from '@/maps/services/context'
import type { MapConfig, MapElement, ObjectState } from '@/maps/types/api'
import { objectDisplayName } from '@/maps/utils/dropdownOptions'
import { hostNamesOf, parseFilterTerms } from '@/maps/utils/objectFilter'

import MapCanvasGrid from './MapCanvasGrid.vue'
import MapCanvasObject from './MapCanvasObject.vue'
import MapGridPlacement from './MapGridPlacement.vue'
import MapLine from './MapLine.vue'

type LineDragMode = 'move' | 'start' | 'end' | 'mid'

const props = defineProps<{
  config: MapConfig
  states: Record<string, ObjectState>
  editMode: boolean
  /** An object is waiting to be dropped: the next canvas click places it. */
  placing: boolean
  /** The grid being placed, where a click at a map position puts it. */
  placingGridAt?: (x: number, y: number) => MapElement | null
  /** Endpoints of the line currently being dragged, from the editor. */
  lineDragPositions: Record<
    string,
    { x: number; y: number; x2: number; y2: number; mid_x?: number | null; mid_y?: number | null }
  >
  selectedObjectId: string | null
  selectedIds?: string[]
  /** The object a line being dragged would bind to on release. */
  lineBindCandidate?: string | null
  iconSizeOverride?: number
  /** Whether the operator may edit this map, which is what makes objects draggable. */
  isAdmin?: boolean
  /** Snap interval, or 0 for free placement. */
  snapGrid?: number
  /**
   * Needle from the map's search bar. Objects that do not match dim rather than
   * disappear, so the map's shape stays readable while the eye finds the match.
   */
  filterNeedle?: string
  problemsOnly?: boolean
  preview?: boolean
  /** Shown on a wall display, which the map fills. */
  kiosk?: boolean
  checkmkUrl?: string | null
}>()

const emit = defineEmits<{
  'object-drag-start': [id: string]
  'object-drag-end': [id: string, x: number, y: number]
  'objects-drag-end': [moves: { id: string; x: number; y: number }[]]
  'object-click': [object: MapElement, event?: MouseEvent]
  'object-dblclick': [object: MapElement]
  'object-properties': [object: MapElement]
  'object-delete': [object: MapElement]
  'object-duplicate': [object: MapElement]
  'object-straighten': [object: MapElement]
  'object-detach': [object: MapElement]
  'object-pin': [object: MapElement]
  'line-drag-start': [event: MouseEvent, object: MapElement, mode: LineDragMode]
  'canvas-click': [event: MouseEvent]
  'marquee-select': [ids: string[], additive: boolean]
  'graph-resize-end': [id: string, width: number, height: number]
  'grid-resize': [id: string, perRow: MapElement['grid_per_row']]
  'grid-resize-end': [id: string, perRow: number]
}>()

const settings = useSettings()
const canvas = useTemplateRef<HTMLElement>('canvas')

const classic = computed(() => props.config.render_mode === 'nagvis_classic')

const backgroundStyle = computed(() => props.config.background_style ?? 'single')
const centered = computed(() => isCentered(props.config, props.preview === true))

const background = useCanvasBackground({
  config: () => props.config,
  measure: () => classic.value || backgroundStyle.value !== 'stretch'
})

const iconSizes = computed(() => ({
  map: props.config.icon_size,
  override: props.iconSizeOverride,
  fallback: settings.settings.value.icon_size
}))

// The classic renderer draws at the background's own pixel size; every other
// renderer derives the space from where the objects are, and keeps an image
// shown at its own size whole.
const extents = useCanvasExtents({
  config: () => props.config,
  backgroundSize: () => (classic.value ? background.naturalSize.value : null),
  minimumSize: () => (backgroundStyle.value === 'single' ? background.naturalSize.value : null),
  iconSizes: () => iconSizes.value,
  classic: () => classic.value
})

const { _t } = usei18n()

const viewport = useCanvasViewport({
  canvas,
  config: () => props.config,
  width: () => space.value.width,
  height: () => space.value.height,
  editMode: () => props.editMode,
  preview: () => props.preview === true,
  classic: () => classic.value,
  fillPane: () => props.kiosk === true,
  centered: () => centered.value,
  backgroundUrl: () => background.url.value,
  backgroundSize: () => (classic.value ? background.naturalSize.value : null),
  backgroundLayout: () => backgroundBox.value
})

// The NagVis-compatible renderer keeps NagVis' labels whole.
const labelWidths = computed(() =>
  classic.value ? new Map<string, number>() : gridLabelWidths(props.config)
)
// Set on the element rather than bound, so a resize does not re-render every object.
watchEffect(() => {
  canvas.value?.style.setProperty('--maps-canvas-scale-x', String(viewport.scale.value.sx))
})

/**
 * The coordinate space the canvas shows. The default renderer fills its pane at
 * one scale for both axes: the map's own space is extended, to the right or
 * below, to the pane's proportions, so a grid cell stays square and nothing is
 * distorted. What is stored as the map's size stays ``extents``. The classic
 * renderer, the settings preview and a centered map show the map's own space as
 * it is.
 */
const space = computed(() => {
  const own = { width: extents.width.value, height: extents.height.value }
  return classic.value || props.preview === true || centered.value
    ? own
    : spaceFillingPane(own, viewport.restingPane.value)
})

const backgroundBox = computed(() =>
  classic.value
    ? null
    : backgroundLayout(
        backgroundStyle.value,
        props.config.background_position ?? 'top_left',
        { width: extents.width.value, height: extents.height.value },
        space.value,
        background.naturalSize.value
      )
)

// The line and label layers draw in display pixels so their strokes and glyphs
// keep their proportions; they need the scale to place themselves against the
// objects.
provide(CANVAS_SCALE, viewport.scale)

function snap(value: number): number {
  return props.snapGrid ? Math.round(value / props.snapGrid) * props.snapGrid : value
}

const drag = useCanvasObjectDrag({
  canvas: () => canvas.value,
  objects: () => props.config.objects,
  selectedIds: () => props.selectedIds,
  toMapCoords: viewport.toMapCoords,
  snap,
  onDragStart: (id) => emit('object-drag-start', id)
})

const resize = useObjectResize({
  surface: () => canvas.value,
  centering: () => ({ x: !classic.value, y: !classic.value })
})

const gridReveal = useGridReveal({
  objects: () => props.config.objects,
  shown: () => layout.placedObjects.value
})

const gridResize = useGridResize({
  surface: () => canvas.value,
  pixelsPerUnit: () => viewport.scale.value.sx,
  onColumns: (id, perRow) => emit('grid-resize', id, perRow)
})

// A click closing a gesture must not also deselect: pointer capture redirects
// it to the canvas, where it would read as a click on empty space.
let swallowNextClick = false

const marquee = useCanvasMarqueeSelect({
  canvas: () => canvas.value,
  objects: () => props.config.objects,
  toMapCoords: viewport.toMapCoords,
  onSelect: (ids, additive) => emit('marquee-select', ids, additive),
  onConsumedClick: () => {
    swallowNextClick = true
  }
})

const { moved } = useMapMotion(() => canvas.value)
const pulsesRest = providePulseCount()
watch(viewport.zoom, moved)
watch(
  viewport.scroller,
  (pane, _, onCleanup) => {
    pane?.addEventListener('scroll', moved, { passive: true })
    onCleanup(() => pane?.removeEventListener('scroll', moved))
  },
  { immediate: true }
)

const pan = useCanvasPan({
  canvas: () => canvas.value,
  scroller: viewport.scroller,
  pannable: () => viewport.overflows.value
})

const menus = useMapObjectMenus({
  config: () => props.config,
  stateOf: (objectId) => props.states[objectId],
  preview: () => props.preview === true
})

function editTarget(object: MapElement | null): MapElement | null {
  return object && editTargetOf(props.config.objects, object)
}

/**
 * Hand a context-menu action its object, closing the menu first: by default
 * what an edit changes, so a grid member's grid.
 */
function withContextObject(
  act: (object: MapElement) => void,
  target: (object: MapElement | null) => MapElement | null = editTarget
): void {
  const object = target(menus.context.object)
  menus.close()
  if (object) {
    act(object)
  }
}

// The member itself: pinning is what a grid member does on its own.
function onContextPin(): void {
  withContextObject(
    (member) => emit('object-pin', member),
    (object) => object
  )
}

function onContextProperties(): void {
  withContextObject((object) => emit('object-properties', object))
}

const found = useSearchMatches({
  terms: () => parseFilterTerms(props.filterNeedle ?? ''),
  hostNames: () => hostNamesOf(props.config.objects)
})

const layout = useCanvasLayout({
  config: () => props.config,
  states: () => props.states,
  width: () => space.value.width,
  height: () => space.value.height,
  filterNeedle: () => props.filterNeedle,
  livestatus: found.matches,
  problemsOnly: () => props.problemsOnly,
  editMode: () => props.editMode,
  classic: () => classic.value,
  draggingId: drag.draggingId,
  dragPositions: () => drag.positions,
  isSelected
})

// No ``reveal``: the canvas scrolls, and the browser scrolls a focused object into view.
const roving = useRovingFocus({
  objects: () => layout.placedObjects.value,
  states: () => props.states,
  nameOf: (object) => objectDisplayName(object, _t),
  root: () => canvas.value
})

const anchors = useCanvasLineAnchors({
  canvas,
  config: () => props.config,
  states: () => props.states,
  dragPositions: () => drag.positions,
  iconSizes: () => iconSizes.value,
  toMapCoords: viewport.toMapCoords,
  scale: () => viewport.scale.value,
  displaySize: viewport.displaySize,
  classic: () => classic.value
})

const cursorClass = computed(() => {
  if (props.placing) {
    return 'maps-map-canvas--placing'
  }
  if (pan.active.value) {
    return 'maps-map-canvas--panning'
  }
  return !props.editMode && viewport.overflows.value ? 'maps-map-canvas--pannable' : ''
})

function isSelected(id: string): boolean {
  return props.selectedIds?.length ? props.selectedIds.includes(id) : props.selectedObjectId === id
}

function onPointerDown(event: PointerEvent): void {
  if (event.button !== 0) {
    return
  }
  swallowNextClick = false
  // While placing, the press belongs to the placement click alone.
  if (props.placing) {
    return
  }
  if (props.editMode) {
    marquee.tryBegin(event)
  } else {
    pan.tryBegin(event)
  }
}

const placingAt = ref<{ x: number; y: number } | null>(null)

const placedGrid = computed(() =>
  props.placing && placingAt.value
    ? (props.placingGridAt?.(placingAt.value.x, placingAt.value.y) ?? null)
    : null
)

watch(
  () => props.placing,
  (placing) => {
    if (!placing) {
      placingAt.value = null
    }
  }
)

function trackPlacing(event: PointerEvent): void {
  const at = viewport.mapPositionOf(event)
  const x = Math.round(at.x)
  const y = Math.round(at.y)
  if (x !== placingAt.value?.x || y !== placingAt.value?.y) {
    placingAt.value = { x, y }
  }
}

function onPointerMove(event: PointerEvent): void {
  if (props.placing && props.placingGridAt) {
    trackPlacing(event)
  }
  if (marquee.move(event) || pan.move(event) || resize.move(event) || gridResize.move(event)) {
    return
  }
  drag.move(event)
}

// A grid's preview is taken back rather than saved, as nobody let go of it.
function onPointerCancel(event: PointerEvent): void {
  gridResize.cancel()
  onPointerUp(event)
}

function onPointerUp(event: PointerEvent): void {
  if (marquee.end() || pan.end()) {
    swallowNextClick = true
    return
  }
  const resized = resize.end()
  if (resized) {
    emit('graph-resize-end', resized.id, resized.size.width, resized.size.height)
    return
  }
  const gridResized = gridResize.end()
  if (gridResized) {
    swallowNextClick = true
    if (gridResized.changed) {
      emit('grid-resize-end', gridResized.id, gridResized.perRow)
    }
    return
  }
  const dragging = drag.draggingId() !== null
  const moves = drag.end()
  if (moves) {
    swallowNextClick = true
    if (moves.length > 1) {
      emit('objects-drag-end', moves)
    } else {
      emit('object-drag-end', moves[0]!.id, moves[0]!.x, moves[0]!.y)
    }
    return
  }
  // A press that moved nothing while placing is the placement click. Otherwise
  // the object's own click handler takes it, and stops it here. The click that
  // follows would deselect what was just placed.
  if (props.placing && (!dragging || !drag.moved())) {
    swallowNextClick = true
    emit('canvas-click', event)
  }
}

function onClick(event: MouseEvent): void {
  if (swallowNextClick) {
    swallowNextClick = false
    return
  }
  menus.close()
  emit('canvas-click', event)
}

function onObjectPointerDown(event: PointerEvent, object: MapElement): void {
  // Right-click has to reach the context-menu event untouched.
  if (event.button === 2) {
    return
  }
  swallowNextClick = false
  if (props.editMode) {
    drag.begin(event, object)
  }
}

function onObjectHover(object: MapElement, event: MouseEvent, anchor: HoverAnchorRect | null) {
  if (props.editMode) {
    return
  }
  gridReveal.enter(object)
  menus.openHover(object, event, { anchorRect: anchor })
}

function onObjectHoverLeave(): void {
  gridReveal.leave()
  if (!props.editMode) {
    menus.hover.scheduleClose()
  }
}

function onObjectActivate(object: MapElement, event?: MouseEvent): void {
  // A press that turned into a real move is not a click on the object.
  if (props.preview || drag.moved()) {
    return
  }
  menus.close()
  emit('object-click', object, event)
}

function onLineClick(line: MapElement): void {
  // A line navigates the way an icon does; in edit mode it selects.
  if (props.editMode) {
    emit('object-click', line)
    return
  }
  onObjectActivate(line)
}

function lineDragCoords(id: string): { dragCoords?: (typeof props.lineDragPositions)[string] } {
  // An optional prop rejects an explicit undefined under
  // exactOptionalPropertyTypes, so it is spread in only when there is a value.
  const dragCoords = props.lineDragPositions[id]
  return dragCoords !== undefined ? { dragCoords } : {}
}

defineExpose({
  getCanvasEl: () => canvas.value,
  focusObject: roving.focusObject,
  getMapPosition: viewport.mapPositionOf,
  resetZoom: viewport.resetZoom,
  getNativeSize: () => ({ w: extents.width.value, h: extents.height.value }),
  /** The coordinate space the canvas element spans, to map pointer positions into. */
  getShownSize: () => ({ w: space.value.width, h: space.value.height })
})
</script>

<template>
  <div
    ref="canvas"
    class="maps-map-canvas"
    :data-map-pulses-rest="pulsesRest ? '' : undefined"
    :class="cursorClass"
    :style="viewport.style.value"
    role="group"
    :aria-label="_t('Map canvas')"
    @keydown="roving.onKeydown"
    @focusin="roving.onFocusin"
    @click="onClick"
    @pointerdown="onPointerDown"
    @pointermove.prevent="onPointerMove"
    @pointerup="onPointerUp"
    @pointercancel="onPointerCancel"
    @pointerleave="placingAt = null"
    @lostpointercapture="gridResize.cancel()"
    @wheel="viewport.onWheel"
  >
    <MapCanvasGrid
      v-if="editMode && (snapGrid ?? 0) > 0"
      :size="snapGrid ?? 0"
      :width="space.width"
      :height="space.height"
    />

    <MapMarqueeBox v-if="marquee.visible.value" :rect="marquee.rect.value" :layer="90" />

    <!-- One layer per distinct stacking order, so lines interleave with the
         objects instead of all sitting in a single backdrop. The layer is
         click-through, so empty areas of a higher layer pass clicks to the
         objects below; the painted line takes its own back. -->
    <svg
      v-for="layer in layout.lineLayers.value"
      :key="`line-layer-${layer.z}`"
      class="maps-map-canvas__line-layer"
      :style="{ zIndex: layer.z }"
    >
      <g v-for="line in layer.lines" :key="line.id" :style="layout.lineStyle(line)">
        <MapLine
          :object="line"
          :states="states"
          :edit-mode="editMode"
          v-bind="lineDragCoords(line.id)"
          :bound-coords="anchors.boundCoordsFor(line)"
          :connection-id="config.connection_id"
          @line-drag-start="(event, mode) => emit('line-drag-start', event, line, mode)"
          @context-menu="(event) => menus.openContext(line, event)"
          @line-click="onLineClick(line)"
          @line-dblclick="emit('object-dblclick', line)"
          @hover="menus.openHover(line, $event)"
          @hover-leave="menus.hover.scheduleClose()"
        />
      </g>
    </svg>

    <MapGridPlacement
      v-if="placedGrid"
      :grid="placedGrid"
      :icon-size="objectIconSize(placedGrid, iconSizes)"
      :box-style="layout.objectStyle(placedGrid)"
    />

    <!-- Before the objects, so they stay on top of the frame they share a layer with. -->
    <MapCanvasObject
      v-if="gridReveal.grid.value && !editMode && !preview"
      inert
      :object="gridReveal.grid.value"
      :states="states"
      :config="config"
      :fallback-icon-size="iconSizes.fallback"
      :icon-size-override="iconSizeOverride"
      :box-style="layout.objectStyle(gridReveal.grid.value)"
      display-only
    />

    <MapCanvasObject
      v-for="object in layout.placedObjects.value"
      :key="object.id"
      :object="object"
      :states="states"
      :config="config"
      :fallback-icon-size="iconSizes.fallback"
      :icon-size-override="iconSizeOverride"
      :selected="isSelected(object.id)"
      :edit-mode="editMode"
      :bind-target="object.id === lineBindCandidate"
      :resize-override="resize.sizes[object.id]"
      :box-style="layout.objectStyle(object)"
      :caption-width="memberLabelWidth(labelWidths, object)"
      :display-only="preview"
      :tab-stop="roving.isTabStop(object.id)"
      @pointer-down="onObjectPointerDown($event, object)"
      @activate="onObjectActivate(object, $event)"
      @double-click="emit('object-dblclick', object)"
      @context-menu="menus.openContext(object, $event)"
      @hover="(event, anchor) => onObjectHover(object, event, anchor)"
      @hover-leave="onObjectHoverLeave"
      @resize-start="resize.begin($event, object)"
      @grid-resize-start="(event, members) => gridResize.begin(event, object, members)"
      @subtree-enter="
        (node, nodeState, event) => !editMode && menus.openSubtreeHover(node, nodeState, event)
      "
      @subtree-leave="!editMode && menus.hover.scheduleClose()"
    />

    <MapZoomResetPill
      :zoom="viewport.zoom.value"
      :visible="viewport.zoom.value !== 1 && !editMode && !preview"
      @reset="viewport.resetZoom"
    />

    <HoverMenu
      v-if="menus.hover.hover.visible && menus.hover.hover.object"
      :object="menus.hover.hover.object"
      :state="menus.hover.state.value"
      :x="menus.hover.hover.x"
      :y="menus.hover.hover.y"
      :anchor-rect="menus.hover.hover.anchorRect"
      :connection-id="config.connection_id"
      :checkmk-url="checkmkUrl ?? null"
      :template="menus.hoverTemplate.value"
      @card-enter="menus.hover.cancelClose()"
      @card-leave="menus.hover.scheduleClose()"
    />

    <ContextMenu
      v-if="menus.context.visible && menus.context.object"
      :object="menus.context.object"
      v-bind="menus.contextState.value"
      :x="menus.context.x"
      :y="menus.context.y"
      :checkmk-url="checkmkUrl ?? null"
      :show-edit="isAdmin && editMode && editTarget(menus.context.object) !== null"
      :edit-mode="editMode"
      :template="menus.contextTemplate.value"
      @close="menus.close()"
      @edit="onContextProperties"
      @duplicate="withContextObject((object) => emit('object-duplicate', object))"
      @delete="withContextObject((object) => emit('object-delete', object))"
      @straighten="withContextObject((object) => emit('object-straighten', object))"
      @detach="withContextObject((object) => emit('object-detach', object))"
      @pin="onContextPin"
    />
  </div>
</template>

<style scoped>
.maps-map-canvas {
  position: relative;
  background: var(--ux-theme-1);
  user-select: none;

  /* Its own stacking context, so an object sent to the back (a negative
     stacking order) stays above the canvas background instead of vanishing
     behind it. */
  isolation: isolate;
}

.maps-map-canvas--placing {
  cursor: crosshair;
}

.maps-map-canvas--panning {
  cursor: grabbing;
}

.maps-map-canvas--pannable {
  cursor: grab;
}

.maps-map-canvas__line-layer {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;

  /* A caption or arrowhead at the canvas edge hangs past it, as a label does. */
  overflow: visible;
  pointer-events: none;
}
</style>
