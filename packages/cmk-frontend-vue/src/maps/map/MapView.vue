<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The page a map is read on: the chrome around the drawing, the map's own
lifecycle, which map type gets to draw, and the surfaces that open over it --
the object slide-in, the monitoring commands and the editing UI.

The view is reused rather than re-created when the map changes -- a rotation or
a click on a map object swaps the name under the same component -- so the
lifecycle is keyed on the name (``useMapLifecycle``) and not on mount.

This is also where the map's own design values are declared, on the view root,
so every painter below inherits one set of them.
-->
<script setup lang="ts">
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkBreadcrumb, { type BreadcrumbItem } from 'cmk-ui-library/components/CmkBreadcrumb'
import CmkLoading from 'cmk-ui-library/components/CmkLoading.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onMounted,
  ref,
  useTemplateRef,
  watch
} from 'vue'

import { savedIndexOf } from '@/maps/api/wire'
import BulkAckModal from '@/maps/map/commands/BulkAckModal.vue'
import MapGridPill from '@/maps/map/components/MapGridPill.vue'
import MapKioskExit from '@/maps/map/components/MapKioskExit.vue'
import MapPlaceholder from '@/maps/map/components/MapPlaceholder.vue'
import MapProblemsPill, { type ProblemCounts } from '@/maps/map/components/MapProblemsPill.vue'
import MapRotationPill from '@/maps/map/components/MapRotationPill.vue'
import MapSitesPill from '@/maps/map/components/MapSitesPill.vue'
import MapStateAlert from '@/maps/map/components/MapStateAlert.vue'
import MapViewTopbar from '@/maps/map/components/MapViewTopbar.vue'
import { deadSiteHostsOf } from '@/maps/map/components/deadSites'
import { useMapEditor } from '@/maps/map/composables/useMapEditor'
import { useMapFullscreen } from '@/maps/map/composables/useMapFullscreen'
import { mapLabels, provideMapLabels } from '@/maps/map/composables/useMapLabels'
import { useMapLifecycle } from '@/maps/map/composables/useMapLifecycle'
import { provideMapPalette } from '@/maps/map/composables/useMapPalette'
import { useMapRotation } from '@/maps/map/composables/useMapRotation'
import { useMapViewState } from '@/maps/map/composables/useMapViewState'
import { usePreviewBridge } from '@/maps/map/composables/usePreviewBridge'
import DetailDrawer from '@/maps/map/detail/DetailDrawer.vue'
import BundleDialog from '@/maps/map/edit/BundleDialog.vue'
import MapEditTools from '@/maps/map/edit/components/MapEditTools.vue'
import MapObjectActionBar, {
  type MapObjectAction
} from '@/maps/map/edit/components/MapObjectActionBar.vue'
import { useElementRect } from '@/maps/map/edit/composables/useElementRect'
import ObjectPropertiesModal, {
  type CloseHow
} from '@/maps/map/edit/properties/ObjectPropertiesModal.vue'
import MapSettingsModal from '@/maps/map/edit/settings/MapSettingsModal.vue'
import type { SettingsFocus } from '@/maps/map/edit/settings/settingsForm'
import type GeoMapViewType from '@/maps/map/geo/GeoMapView.vue'
import type { GeoMapViewport } from '@/maps/map/geo/geo'
import { useGridMembers } from '@/maps/map/static/composables/useGridMembers'
import { gridOffer, mapGrids } from '@/maps/map/static/gridMembers'
import type { NavTarget } from '@/maps/services/NavigationService'
import {
  useAuth,
  useConnections,
  useMaps,
  useMapsApis,
  useNavigation,
  useSettings,
  useStates,
  useToast
} from '@/maps/services/context'
import MapsConfirmDialog from '@/maps/shared/components/MapsConfirmDialog.vue'
import { type ObjectRefusal, errorText, objectRefusalOf } from '@/maps/shared/errorText'
import type { CommandTarget, MapElement, MapRead, ObjectState } from '@/maps/types/api'
import type { AnchorRect } from '@/maps/utils/anchorRect'
import { resolveCheckmkUrl } from '@/maps/utils/deploymentBase'
import {
  gridsDeletedAlong,
  objectDeleteTitle,
  objectDisplayName
} from '@/maps/utils/dropdownOptions'
import { buildCheckmkUrl, openUrl } from '@/maps/utils/mapNavigation'
import { derivesItsContent, monitoringObjectId, newMapElement } from '@/maps/utils/model'
import { asBoundObject } from '@/maps/utils/naming'

// Lazy, one chunk per map type: leaflet rides with the geo map and d3 with the
// flow map, so opening a static map downloads neither. The type imports beside
// them are erased at build, so they pull nothing in.
const flowMapView = defineAsyncComponent(() => import('@/maps/map/flow/FlowMapView.vue'))
const folderTreeMapView = defineAsyncComponent(
  () => import('@/maps/map/foldertree/FolderTreeMapView.vue')
)
const presentationMapView = defineAsyncComponent(
  () => import('@/maps/map/presentation/PresentationMapView.vue')
)
const radarMapView = defineAsyncComponent(() => import('@/maps/map/radar/RadarMapView.vue'))
const staticMapView = defineAsyncComponent(() => import('@/maps/map/static/StaticMapView.vue'))
const geoMapView = defineAsyncComponent(() => import('@/maps/map/geo/GeoMapView.vue'))

const i18n = usei18n()
const { _t } = i18n
const toast = useToast()
const nav = useNavigation()
const auth = useAuth()
const { objects } = useMapsApis()
const mapsStore = useMaps()
const statesStore = useStates()
const connectionsStore = useConnections()
const settingsStore = useSettings()

const mapName = computed(() => nav.state.name ?? '')
const isKiosk = computed(() => nav.state.kiosk)
const isPreview = computed(() => nav.state.preview)

const { openKioskInNewTab, exitFullscreen } = useMapFullscreen(mapName, isKiosk)

const mapConfig = computed(() => mapsStore.currentMap.value)
const canEdit = computed(() => mapsStore.mayEdit(mapName.value))
/**
 * The open map as the settings form wants it: the daemon config, plus what the
 * GUI keeps beside it — ownership, sharing and the right to delete.
 *
 * Both halves are required. The form saves ``public`` on every save, so a
 * guessed sharing scope would read as private and unpublish a shared map on an
 * unrelated edit — hence ``null`` until the map is loaded.
 */
const mapConfigAsRead = computed<MapRead | null>(() => {
  const cfg = mapConfig.value
  const access = mapsStore.currentMapAccess.value
  if (!cfg || !access) {
    return null
  }
  const { objects, ...rest } = cfg
  return {
    ...rest,
    ...access,
    icon_size: cfg.icon_size ?? null,
    rotation_pools: cfg.rotation_pools ?? [],
    view_type: cfg.view.type,
    object_count: objects.length,
    has_grid: mapGrids(cfg).length > 0
  }
})
const isGeoMap = computed(() => mapConfig.value?.view.type === 'geo')
const isFlowmap = computed(() => mapConfig.value?.view.type === 'flow')
const isRadar = computed(() => mapConfig.value?.view.type === 'radar')
const isFolderTree = computed(() => mapConfig.value?.view.type === 'foldertree')
const statesArrived = computed(() => statesStore.lastUpdate.value !== null)
const liveStatus = computed(() => (mapsStore.error.value ? null : statesStore.liveStatus.value))
/** Whether the map's own chrome says what is not current; radar and folder tree say it in their own flow. */
const showsMapState = computed(() => !isPreview.value && !isRadar.value && !isFolderTree.value)
const isPresentation = computed(() => mapConfig.value?.view.type === 'presentation')
const showsDerivedContent = computed(() => derivesItsContent(mapConfig.value?.view))

const mapFilterNeedle = ref('')
watch(mapName, () => {
  mapFilterNeedle.value = ''
})

const isLoading = computed(
  () => mapsStore.loading.value || (statesStore.initialLoad.value && !mapsStore.error.value)
)

const checkmkUrl = computed(() => {
  const bid = mapConfig.value?.connection_id
  const connUrl = bid
    ? (connectionsStore.connections.value.find((b) => b.id === bid)?.checkmk_url ?? null)
    : null
  return connUrl ?? resolveCheckmkUrl()
})

const editor = useMapEditor()
useGridMembers(() => editor.editMode.value)

const gridStates = computed(() =>
  mapGrids(mapConfig.value)
    .map((grid) => statesStore.states.value[grid.id])
    .filter((state) => state !== undefined)
)
// Its own state is stale only when there is nothing left to show.
const gridFailed = computed(() => gridStates.value.some((state) => state.stale))
const gridTruncated = computed(() => gridStates.value.some((state) => state.grid_truncated))
const objectGridOffer = computed(() => gridOffer(mapConfig.value))

const { rotationCountdown, rotationPaused, stopRotation, scheduleRotation, toggleRotationPause } =
  useMapRotation(mapName, editor.editMode)

// Declared on the view root so everything below inherits the palette.
const root = useTemplateRef<HTMLElement>('root')
provideMapPalette(root)
provideMapLabels(computed(() => mapLabels(mapConfig.value, settingsStore.settings.value)))

const geoMapViewRef = useTemplateRef<InstanceType<typeof GeoMapViewType>>('geoMapViewRef')

// Which element the action bar hangs off. The selection is an id -- it is made
// by click, by marquee, by keyboard and by placing a new object -- so the node
// is looked up inside this view, the way the canvas' own gestures do
// (``useCanvasLineAnchors``), rather than reached for across the document.
const selectedObjectEl = ref<HTMLElement | null>(null)
// Bumped on every geo-map pan/zoom so the action bar re-anchors to the marker:
// panning moves the whole marker pane, which no marker's own element sees.
const geoViewTick = ref(0)
const selectedRect = useElementRect(selectedObjectEl, () => geoViewTick.value)

watch(
  [() => editor.selectedObjectId.value, () => geoViewTick.value],
  async ([id]) => {
    await nextTick()
    const el = id
      ? (root.value?.querySelector<HTMLElement>(`[data-object-id="${CSS.escape(id)}"]`) ?? null)
      : null
    // An object drawn beyond its own box, a grid's frame, names that part.
    selectedObjectEl.value = el?.querySelector<HTMLElement>('[data-object-anchor]') ?? el
  },
  { immediate: true }
)

// The editing controls are for whoever may change *this* map, and only while
// the view is not doing something else: a kiosk screen, a live preview, or
// triage in the detail drawer.
const showsEditTools = computed(
  () =>
    canEdit.value &&
    !isKiosk.value &&
    !isPreview.value &&
    !!mapConfig.value &&
    !showsDerivedContent.value &&
    !drawerObject.value
)

// The toolbar belongs to a settled selection: not behind the properties card
// it opens, and not while another object is being placed.
const showsActionBar = computed(
  () =>
    editor.editMode.value &&
    !!editor.selectedObjectId.value &&
    !propsModalObject.value &&
    !editor.draft.type
)

// The edit tools keep their place under an open dialog, but not the keyboard:
// every one of these covers the map with a backdrop, so a key pressed in one
// belongs to it and not to the object behind it.
const editKeyboardActive = computed(
  () =>
    !propsModalObject.value &&
    !showSettings.value &&
    !deleteTargetObject.value &&
    !bulkDeleteOpen.value &&
    !bundleDialogOpen.value &&
    !bulkAckModal.value
)

const selectedObjectAnchor = computed<AnchorRect | null>(() => {
  if (!selectedObjectEl.value || selectedRect.width === 0) {
    return null
  }
  return {
    left: selectedRect.left,
    top: selectedRect.top,
    right: selectedRect.right,
    bottom: selectedRect.bottom
  }
})

const propsModalObject = ref<MapElement | null>(null)
/** Why the properties could not be saved, shown on the card that is kept open. */
const propsRefusal = ref<ObjectRefusal | null>(null)

// A save in the background that fails leaves the map as it is on screen.
watch(
  () => mapsStore.saveError.value,
  (failure) => {
    if (failure) {
      toast.error(failure.text)
    }
  }
)

/**
 * The object a click on the canvas just created, until its properties are saved.
 * Placing writes it straight away so the spot can be judged, so cancelling the
 * properties has to take it back out.
 */
const justPlacedId = ref<string | null>(null)

const deleteTargetObject = ref<MapElement | null>(null)
const bulkDeleteOpen = ref(false)

/** One place for what the selected object's toolbar can trigger. */
function onObjectAction(action: MapObjectAction): void {
  const object = selectedObject.value
  if (!object) {
    return
  }
  switch (action) {
    case 'edit':
      openPropsModal(object)
      break
    case 'duplicate':
      void editor.duplicateSelected()
      break
    case 'detach':
      onObjectDetach(object)
      break
    case 'front':
      void editor.moveSelectedLayer('front')
      break
    case 'back':
      void editor.moveSelectedLayer('back')
      break
    case 'bundle':
      bundleDialogOpen.value = true
      break
    case 'unbundle':
      void editor.unbundleSelected()
      break
    case 'delete':
      deleteSelection()
      break
  }
}

/** Deleting several objects at once is confirmed as a group, not one by one. */
function deleteSelection() {
  if (editor.selectedCount.value > 1) {
    bulkDeleteOpen.value = true
  } else {
    deleteTargetObject.value = selectedObject.value
  }
}

async function confirmBulkDelete() {
  bulkDeleteOpen.value = false
  await editor.deleteAllSelected()
}

const bulkDeleteAlong = computed(() => {
  if (!bulkDeleteOpen.value) {
    return untranslated('')
  }
  const objects = mapConfig.value?.objects ?? []
  const ids = new Set(editor.selectedIds.value)
  const grids = objects.filter((o) => o.type === 'grid' && ids.has(o.id))
  return gridsDeletedAlong(grids, i18n, objects) ?? untranslated('')
})

const deleteDialogTitle = computed(() => {
  const obj = deleteTargetObject.value
  return obj ? objectDeleteTitle(obj, i18n, mapConfig.value?.objects ?? []) : _t('Delete object')
})

function openPropsModal(obj: MapElement) {
  editor.selectObject(obj.id)
  propsModalObject.value = obj
}

function onObjectPlaced() {
  const obj = selectedObject.value
  if (!obj) {
    return
  }
  justPlacedId.value = obj.id
  openPropsModal(obj)
}

// The viewport the geo map opens on is part of the map's settings, so picking
// it here opens the settings slide-in with the picked viewport in hand.
function onSaveGeoMapViewport(at: GeoMapViewport) {
  settingsGeoMapView.value = { ...at }
  settingsParentMapSize.value = geoMapViewRef.value?.getContainerSize() ?? null
  showSettings.value = true
}

function _closePropsModal() {
  propsModalObject.value = null
  justPlacedId.value = null
  propsRefusal.value = null
}

/**
 * Cancelling the modal takes back an object that only exists because of it. A
 * click on the map beside the card keeps it where it was placed.
 */
async function onPropsModalClose(how: CloseHow) {
  const placed = how === 'cancel' && justPlacedId.value !== null ? propsModalObject.value : null
  _closePropsModal()
  if (placed) {
    editor.discardPlaced(placed.id)
  }
}

async function onPropsModalSave(updates: Record<string, unknown>) {
  const object = propsModalObject.value
  if (!object) {
    _closePropsModal()
    return
  }
  propsRefusal.value = null
  // What else is still waiting goes first, so a failure below is this card's.
  await mapsStore.flushSave()
  const restore = editor.updateObjectProperties(object.id, updates)
  const failure = await mapsStore.flushSave({ quiet: true })
  if (failure !== null) {
    // Taken back, so the next save does not carry what was refused; the card
    // keeps the input to correct.
    restore()
    const map = mapsStore.currentMap.value
    const index = map ? savedIndexOf(map, object.id) : -1
    const filter = typeof updates.object_filter === 'string' ? updates.object_filter : ''
    propsRefusal.value = objectRefusalOf(failure, index, filter)
    return
  }
  justPlacedId.value = null
  _closePropsModal()
}

/** Deleting goes through the selection, whichever surface asked for it. */
async function deleteObject(obj: MapElement) {
  editor.selectObject(obj.id)
  await editor.deleteAllSelected()
}

/** A line bound to an object follows it; detaching frees its endpoints. */
function onObjectDetach(obj: MapElement) {
  void editor.updateObjectProperties(obj.id, { start_ref: null, end_ref: null })
}

async function onPropsModalDelete() {
  const obj = propsModalObject.value
  _closePropsModal()
  if (obj) {
    await deleteObject(obj)
  }
}

function onPropsModalDetach() {
  const obj = propsModalObject.value
  _closePropsModal()
  if (obj) {
    onObjectDetach(obj)
  }
}

function onToggleEditMode() {
  editor.toggleEditMode()
}

function onObjectDelete(obj: MapElement) {
  deleteTargetObject.value = obj
}

async function confirmObjectDelete() {
  const obj = deleteTargetObject.value
  deleteTargetObject.value = null
  if (obj) {
    await deleteObject(obj)
  }
}

const selectedObject = computed<MapElement | null>(() => {
  if (!editor.selectedObjectId.value || !mapConfig.value) {
    return null
  }
  return mapConfig.value.objects.find((o) => o.id === editor.selectedObjectId.value) ?? null
})

const selectedHostCount = computed(() => {
  const ids = new Set(editor.selectedIds.value)
  return (mapConfig.value?.objects ?? []).filter(
    (o) =>
      ids.has(o.id) &&
      o.type === 'host' &&
      o.host_name &&
      o.lat !== null &&
      o.lat !== undefined &&
      o.lng !== null &&
      o.lng !== undefined
  ).length
})
const canBundle = computed(() => isGeoMap.value && selectedHostCount.value >= 2)
const selectedIsBundle = computed(
  () => editor.selectedCount.value <= 1 && !!selectedObject.value?.bundle_kind
)

const bundleDialogOpen = ref(false)
function onBundleConfirm(payload: { name: string; kind: 'static' | 'location' }) {
  bundleDialogOpen.value = false
  void editor.bundleSelected(payload.name, payload.kind)
}

// ---- Detail drawer (shared across the static and geo maps) ----

const detailDrawerObject = ref<MapElement | null>(null)
// Drilldown targets (foldertree host/service leaves, BI aggregation leaves)
// never enter the SSE states store, so the drawer has no live state to key
// off their synthesized ids. Capture the clicked node's state here so the
// drawer still shows status/output/age.
const drawerSeedState = ref<ObjectState | null>(null)
const detailDrawerState = computed(() => {
  const obj = detailDrawerObject.value
  if (!obj) {
    return undefined
  }
  const live = statesStore.states.value[obj.id]
  if (live) {
    return live
  }
  if (drawerSeedState.value?.object_id === obj.id) {
    return drawerSeedState.value
  }
  return undefined
})

// All host MapElements on this map, keyed by hostname so the Drawer's
// topology section can decide whether a parent/child entry can highlight on
// the map (vs. just linking to Checkmk).
const selectableHostNames = computed(() =>
  (mapConfig.value?.objects ?? [])
    .filter((o) => o.type === 'host' && o.host_name)
    .map((o) => o.host_name as string)
)

function onSelectHost(
  hostName: string,
  serviceDescription?: string | null,
  seed?: Omit<ObjectState, 'object_id'> | null
) {
  // Prefer a real map-object so toolbar actions (ack/downtime) bind to the
  // operator's curated entry. Fall back to a synthesised object so members
  // discovered via the hostgroup drawer (often not placed on the map)
  // still open in the same slidein — the parent state cycle lifts onto the
  // standard host/service-detail-fetch watch automatically.
  const objs = mapConfig.value?.objects ?? []
  const real = objs.find((o) => {
    if (o.type === 'service') {
      return (
        o.host_name === hostName &&
        (serviceDescription ? o.service_description === serviceDescription : true)
      )
    }
    return o.type === 'host' && o.host_name === hostName
  })
  if (real) {
    detailDrawerObject.value = real
    return
  }
  const transientId = `transient:${monitoringObjectId(hostName, serviceDescription ?? null)}`
  // Transient objects have no SSE state entry; a caller-provided seed (e.g.
  // a BI leaf's node state) keeps the drawer's status pane populated — same
  // mechanism the foldertree drilldown uses via folderNodeToState.
  if (seed) {
    drawerSeedState.value = { ...seed, object_id: transientId }
  }
  detailDrawerObject.value = newMapElement({
    id: transientId,
    type: serviceDescription ? 'service' : 'host',
    host_name: hostName,
    ...(serviceDescription ? { service_description: serviceDescription } : {}),
    z: 0
  })
}

function closeDetail() {
  detailDrawerObject.value = null
  drawerSeedState.value = null
}

/**
 * A folder tree's leaves are not in the state stream -- the flat host list is
 * empty by design and services are fetched on demand -- so the leaf arrives
 * with the state its tree node carries, and the drawer is seeded with it.
 */
function onFolderSelect(object: MapElement, state: ObjectState): void {
  drawerSeedState.value = state
  onObjectClick(object)
}

/**
 * Bulk-acknowledge contributing leaves of a BI aggregation. Opens the
 * BulkAckModal — that previews the targets, lets the operator review/edit
 * the comment (pre-filled with "Bulk-ack: <aggregation_id>" so audit logs
 * trace back to the originating aggregation), and runs the per-leaf ack
 * loop with progress feedback: N acks have no atomic undo, so a misclick must
 * not fire them.
 */
function onDetailBulkAcknowledge(targets: CommandTarget[]) {
  if (!targets.length) {
    return
  }
  const obj = detailDrawerObject.value
  const aggregationId = obj?.aggregation_id ?? obj?.id ?? 'unknown'
  bulkAckModal.value = { aggregationId, targets }
}

const bulkAckModal = ref<{
  aggregationId: string
  targets: CommandTarget[]
} | null>(null)

/**
 * What a click on an object leads to. In edit mode it selects; otherwise the
 * object's own link wins, a map object navigates, Ctrl+Click leaves for
 * Checkmk -- and a plain click opens the object's slide-in.
 */
function onObjectClick(obj: MapElement, event?: MouseEvent) {
  if (editor.editMode.value) {
    const additive = !!(event && (event.shiftKey || event.ctrlKey || event.metaKey))
    editor.selectObject(obj.id, additive)
    return
  }
  if (mapConfig.value?.click_action === 'none') {
    return
  }
  if (obj.url) {
    // A wall display has no way back to the map it showed.
    openUrl(obj.url, isKiosk.value ? '_blank' : obj.url_target || '_blank')
    return
  }
  const bound = asBoundObject(obj)
  if (bound.type === 'map' && bound.map_name) {
    // A link leaves the rotation: who follows one wants to stay on its map.
    const target: NavTarget = { view: 'map', name: bound.map_name, kiosk: nav.state.kiosk }
    if (obj.url_target && obj.url_target !== '_self') {
      openUrl(nav.href(target), obj.url_target)
    } else {
      nav.navigate(target)
    }
    return
  }
  if (event && (event.ctrlKey || event.metaKey)) {
    const cmkUrl = buildCheckmkUrl(obj, checkmkUrl.value, statesStore.getState(obj.id)?.site_id)
    if (cmkUrl) {
      openUrl(cmkUrl, '_blank')
    }
    return
  }
  // Decorative objects without a monitored target have nothing to show in
  // the drawer. Click is a no-op rather than an empty drawer.
  if (!objectHasMonitoringTarget(bound)) {
    return
  }
  // The drawer keys off `type` to fetch state and render the right tabs.
  detailDrawerObject.value = bound
}

function objectHasMonitoringTarget(obj: MapElement): boolean {
  switch (obj.type) {
    case 'host':
    case 'service':
      return Boolean(obj.host_name)
    case 'hostgroup':
    case 'servicegroup':
      return Boolean(obj.group_name)
    case 'dyngroup':
      // Hosts at a location bundle's coordinate join it, whatever it stored.
      return obj.bundle_kind
        ? obj.bundle_kind === 'location' || Boolean(obj.bundle_hosts?.length)
        : Boolean(obj.object_filter)
    case 'aggregation':
      return Boolean(obj.aggregation_id)
    default:
      return false
  }
}

/**
 * A host dropped onto a geo map goes where the host is, if monitoring knows:
 * asking the operator to find a site on the globe by hand would be absurd.
 */
async function onStartPlacing() {
  const draft = editor.draft
  if (isGeoMap.value && mapConfig.value?.connection_id && draft.host_name) {
    try {
      const geo = await objects.fetchHostGeo(draft.host_name)
      if (geo) {
        editor.startPlacing()
        await editor.placeAtLatLng(geo.lat, geo.lng)
        onObjectPlaced()
        return
      }
    } catch {
      // Geo lookup failed (host unknown to the site or connection down); fall
      // through to plain placing so the operator can still drop the object.
    }
  }
  editor.startPlacing()
}

const FLOW_PROBLEMS_DEFAULT: ProblemCounts = {
  down: 0,
  unreachable: 0,
  critical: 0,
  warning: 0,
  unknown: 0,
  hostsWithProblems: 0
}
const flowProblems = ref<ProblemCounts>({ ...FLOW_PROBLEMS_DEFAULT })
const flowDrawerObject = ref<MapElement | null>(null)
// Only the flow map itself reports its slide-in closing, so if it goes away
// with one open — a rotation to another map type — nothing would ever clear
// this, and the dimmed topbar and its breadcrumb would outlive the node.
watch(isFlowmap, (flow) => {
  if (!flow) {
    flowDrawerObject.value = null
  }
})
const drawerObject = computed<MapElement | null>(
  () => detailDrawerObject.value ?? flowDrawerObject.value
)
// The map itself stays the breadcrumb's last level until a slide-in is open:
// then the map name links back to the bare map.
const breadcrumbItems = computed<BreadcrumbItem[]>(() => {
  const mapTitle = mapConfig.value?.alias || mapName.value
  const items: BreadcrumbItem[] = [{ title: _t('Maps'), link: nav.href({ view: 'home' }) }]
  if (drawerObject.value) {
    items.push({ title: mapTitle, link: nav.href({ view: 'map', name: mapName.value }) })
    items.push({ title: objectDisplayName(drawerObject.value, _t), link: null })
  } else {
    items.push({ title: mapTitle, link: null })
  }
  return items
})

// The map types that show it read this from the same place, so a flow map and
// a folder tree are not passed it.
const { problemsOnly } = useMapViewState()

watch(mapName, () => {
  flowProblems.value = { ...FLOW_PROBLEMS_DEFAULT }
  closeDetail()
  _closePropsModal()
})
const showSettings = ref(false)
const settingsGeoMapView = ref<GeoMapViewport | null>(null)
const settingsFocus = ref<SettingsFocus | null>(null)
const settingsParentMapSize = ref<{ width: number; height: number } | null>(null)

// The picker runs on the map itself: the geo map's view shows the banner and
// answers with the viewport the operator arrived at.
async function onSettingsPickGeoMapView(done: (at: GeoMapViewport | null) => void) {
  done((await geoMapViewRef.value?.pickViewport()) ?? null)
}

// The map list opens a map straight in its settings or its editor. Acted on
// once the map and the right to edit it are known, then dropped from the URL,
// so a reload shows the map as usual.
watch(
  () => [nav.state.open, mapConfigAsRead.value] as const,
  ([open, map]) => {
    if (!open || !map) {
      return
    }
    if (open === 'settings') {
      if (canEdit.value) {
        openSettings()
      }
    } else if (showsEditTools.value && !editor.editMode.value) {
      editor.toggleEditMode()
    }
    nav.replace({
      view: 'map',
      name: map.name,
      kiosk: nav.state.kiosk,
      preview: nav.state.preview,
      rotation: nav.state.rotation
    })
  },
  // After the render: the geo map's settings take its size from the mounted view.
  { immediate: true, flush: 'post' }
)

function onSettingsGeoMapViewChange(at: GeoMapViewport) {
  geoMapViewRef.value?.setViewport(at)
}

function openSettings(focus: SettingsFocus | null = null) {
  if (!mapConfig.value) {
    return
  }
  settingsFocus.value = focus
  settingsGeoMapView.value = null
  settingsParentMapSize.value = isGeoMap.value
    ? (geoMapViewRef.value?.getContainerSize() ?? null)
    : null
  showSettings.value = true
}

async function onSettingsUpdated() {
  // The daemon resolves the config it was handed at connect, so a changed
  // connection, filter or auto source only applies once it is registered
  // again. ``initialLoad`` shows the view's spinner instead of any map in the gap.
  stopRotation()
  const map = mapsStore.currentMap.value
  scheduleRotation(map)
  if (!map) {
    return
  }
  // As on a connect, a failed register still settles the auto-source hosts.
  let registered = true
  try {
    await statesStore.reregisterSavedWithIndicator()
  } catch (e) {
    toast.error(errorText(e, _t('Live update failed')))
    registered = false
  }
  mapsStore.loadAutoObjects(map.name, registered).catch((e: unknown) => {
    toast.error(errorText(e, _t('Live update failed')))
  })
}

useMapLifecycle({
  mapName: () => mapName.value,
  onMapChanged: () => editor.resetForNewMap(),
  rotation: { stop: stopRotation, schedule: scheduleRotation },
  editing: () => editor.editMode.value
})

usePreviewBridge({ preview: () => isPreview.value })

onMounted(() => {
  if (auth.canConfigure.value || auth.canCreateMaps.value) {
    void connectionsStore.fetch()
  }
})

// A bulk ack's effect shows up in monitoring a moment later, so closing it
// asks the state stream for a fresh picture -- the same thing the slide-in's
// own commands do. A dialog the operator dismissed without sending anything has
// nothing to show.
function closeBulkAckModal(sent: boolean): void {
  bulkAckModal.value = null
  if (sent) {
    statesStore.refreshAfterCommand()
  }
}
</script>

<template>
  <div ref="root" class="maps-map-view" role="region" :aria-label="_t('Map view')">
    <MapViewTopbar
      v-if="!isKiosk && !isPreview"
      :live-status="liveStatus"
      :can-edit="canEdit"
      :editing="editor.editMode.value"
      :rotation-seconds="rotationCountdown"
      :rotation-paused="rotationPaused"
      :dimmed="!!drawerObject"
      @toggle-rotation="toggleRotationPause"
      @open-full-screen="openKioskInNewTab"
      @open-settings="openSettings()"
    >
      <template #breadcrumb>
        <CmkBreadcrumb :items="breadcrumbItems" />
      </template>
      <template #status>
        <MapProblemsPill v-if="isFlowmap" :problems="flowProblems" />
        <MapSitesPill
          v-if="showsMapState && mapConfig && statesStore.deadSites.value.length"
          :dead-sites="statesStore.deadSites.value"
          :dead-site-hosts="deadSiteHostsOf(mapConfig.view)"
        />
        <MapGridPill
          v-if="showsMapState && (gridTruncated || gridFailed)"
          :failed="gridFailed"
          :can-edit="canEdit"
        />
      </template>
    </MapViewTopbar>

    <div v-if="isKiosk" class="maps-map-view__kiosk-corner">
      <MapKioskExit @exit="exitFullscreen" />
      <!-- Kiosk mode has no topbar, and a wall should not change maps unannounced.
           It sits under the exit: the other corners hold the maps' own controls. -->
      <MapRotationPill
        v-if="rotationCountdown > 0"
        :seconds="rotationCountdown"
        :paused="rotationPaused"
        kiosk
        @toggle="toggleRotationPause"
      />
    </div>

    <!-- Map area + optional edit panel. The detail drawer opens over it, so it
         stays under the topbar. -->
    <div class="maps-map-view__shell">
      <div v-if="isLoading" class="maps-map-view__loading">
        <CmkLoading />
        <span>{{ _t('Loading map…') }}</span>
      </div>
      <geo-map-view
        v-if="isGeoMap"
        ref="geoMapViewRef"
        v-model:filter-needle="mapFilterNeedle"
        v-model:problems-only="problemsOnly"
        :config="mapConfig"
        :states="statesStore.states.value"
        :editor="editor"
        :error="mapsStore.error.value"
        :preview="isPreview"
        :can-edit="canEdit"
        :checkmk-url="checkmkUrl"
        @object-click="onObjectClick"
        @object-properties="openPropsModal"
        @object-delete="onObjectDelete"
        @placed="onObjectPlaced"
        @view-changed="geoViewTick++"
        @save-viewport="onSaveGeoMapViewport"
        @open-settings="openSettings"
      />

      <radar-map-view
        v-else-if="isRadar"
        v-model:filter-needle="mapFilterNeedle"
        v-model:problems-only="problemsOnly"
        :config="mapConfig"
        :error="mapsStore.error.value"
        :preview="isPreview"
        @object-click="onObjectClick"
      />

      <folder-tree-map-view
        v-else-if="isFolderTree"
        v-model:filter-needle="mapFilterNeedle"
        :config="mapConfig"
        :error="mapsStore.error.value"
        :preview="isPreview"
        :kiosk="isKiosk"
        :checkmk-url="checkmkUrl"
        @select="onFolderSelect"
      />

      <flow-map-view
        v-else-if="isFlowmap"
        v-model:filter-needle="mapFilterNeedle"
        :config="mapConfig"
        :error="mapsStore.error.value"
        :can-edit="canEdit"
        :kiosk="isKiosk"
        :preview="isPreview"
        :checkmk-url="checkmkUrl"
        @update:problems="flowProblems = $event"
        @drawer-object="flowDrawerObject = $event"
      />

      <presentation-map-view
        v-else-if="isPresentation"
        :config="mapConfig"
        :can-edit="canEdit"
        :edit-mode="editor.editMode.value"
        :kiosk="isKiosk"
        :preview="isPreview"
        :checkmk-url="checkmkUrl"
        @object-click="onObjectClick"
      />

      <static-map-view
        v-else-if="mapConfig"
        v-model:filter-needle="mapFilterNeedle"
        v-model:problems-only="problemsOnly"
        :config="mapConfig"
        :states="statesStore.states.value"
        :states-arrived="statesArrived"
        :grid-failed="gridFailed"
        :editor="editor"
        :error="mapsStore.error.value"
        :can-edit="canEdit"
        :kiosk="isKiosk"
        :preview="isPreview"
        :checkmk-url="checkmkUrl"
        @object-click="onObjectClick"
        @object-properties="openPropsModal"
        @object-delete="onObjectDelete"
        @placed="onObjectPlaced"
      />
      <!-- Not the static view's own, so fetching a map of another type does not
           load that view's code. None while loading: a screen reader would
           announce a missing map under the overlay. -->
      <MapPlaceholder
        v-else-if="!isLoading"
        :message="mapsStore.error.value ?? _t('Map not found')"
        :variant="mapsStore.error.value ? 'error' : 'empty'"
      />

      <!-- Kiosk mode has no topbar to say it in, and nothing on a wall display
           is clicked, so there it sits over the map's bottom edge. -->
      <MapStateAlert
        v-if="isKiosk && showsMapState && mapConfig"
        class="maps-map-view__state-alert"
        :status="statesStore.liveStatus.value"
        :dead-sites="statesStore.deadSites.value"
        :dead-site-hosts="deadSiteHostsOf(mapConfig.view)"
      />

      <CmkAlert
        v-if="mapsStore.saveConflict.value"
        class="maps-map-view__save-conflict"
        variant="warning"
        :heading="_t('Someone else saved this map')"
        :text="
          _t(
            'Your changes since then are not saved. Reload the map to see theirs, or overwrite them with yours.'
          )
        "
        :main-button="{ title: _t('Reload'), onclick: () => void mapsStore.reloadOnConflict() }"
        :optional-button="{
          title: _t('Overwrite'),
          onclick: () => void mapsStore.overwriteOnConflict()
        }"
      />

      <!-- Shared detail drawer for static / geo map / radar maps -->
      <DetailDrawer
        v-if="!isFlowmap"
        :object="detailDrawerObject"
        :state="detailDrawerState"
        :checkmk-url="checkmkUrl"
        :connection-id="detailDrawerObject?.connection_id ?? mapConfig?.connection_id ?? null"
        :map-name="mapConfig?.name ?? null"
        :selectable-hosts="selectableHostNames"
        :unattended="isKiosk || isPreview"
        @close="closeDetail"
        @select-host="onSelectHost"
        @bulk-acknowledge="onDetailBulkAcknowledge"
      />
    </div>

    <BulkAckModal
      v-if="bulkAckModal"
      :origin="bulkAckModal.aggregationId"
      :targets="bulkAckModal.targets"
      @close="closeBulkAckModal"
    />

    <!-- The editing controls and the selected object's toolbar, over the map.
         Both step aside while the detail drawer is open: that is triage, not
         editing. -->
    <Teleport to="#app">
      <MapEditTools
        v-if="showsEditTools"
        :editor="editor"
        :connection-id="mapConfig?.connection_id ?? ''"
        :keyboard-active="editKeyboardActive"
        :offers-add-object="!isPresentation"
        :grid-offer="objectGridOffer"
        :offers-snap-grid="!isGeoMap && !isPresentation"
        :beside-inspector="isPresentation && editor.editMode.value"
        @start-placing="onStartPlacing()"
        @toggle-edit-mode="onToggleEditMode"
        @delete-selection="onObjectAction('delete')"
        @duplicate-selection="onObjectAction('duplicate')"
      />
    </Teleport>

    <Teleport to="#app">
      <Transition
        enter-from-class="maps-map-view__bar-enter-from"
        enter-active-class="maps-map-view__bar-enter-active"
        leave-to-class="maps-map-view__bar-leave-to"
        leave-active-class="maps-map-view__bar-leave-active"
      >
        <MapObjectActionBar
          v-if="showsActionBar && selectedObject && selectedObjectAnchor"
          :anchor="selectedObjectAnchor"
          :object="selectedObject"
          :selected-count="editor.selectedCount.value"
          :can-bundle="canBundle"
          :is-bundle="selectedIsBundle"
          @act="onObjectAction"
        />
      </Transition>
    </Teleport>

    <MapsConfirmDialog
      :open="!!deleteTargetObject"
      variant="error"
      :title="deleteDialogTitle"
      :confirm-label="_t('Delete')"
      @confirm="confirmObjectDelete"
      @cancel="deleteTargetObject = null"
    />

    <MapsConfirmDialog
      :open="bulkDeleteOpen"
      variant="error"
      :title="_t('Delete %{n} objects?', { n: editor.selectedCount.value })"
      :message="bulkDeleteAlong"
      :confirm-label="_t('Delete')"
      @confirm="confirmBulkDelete"
      @cancel="bulkDeleteOpen = false"
    />

    <BundleDialog
      v-if="bundleDialogOpen"
      :host-count="selectedHostCount"
      @confirm="onBundleConfirm"
      @close="bundleDialogOpen = false"
    />

    <Teleport to="#app">
      <ObjectPropertiesModal
        v-if="propsModalObject"
        :object="propsModalObject"
        :state="statesStore.states.value[propsModalObject.id]"
        :connection-id="mapConfig?.connection_id ?? ''"
        :map-type="mapConfig?.view.type"
        :map-icon-size="mapConfig?.icon_size ?? settingsStore.settings.value.icon_size"
        :map-objects="mapConfig?.objects ?? []"
        :classic="mapConfig?.render_mode === 'nagvis_classic'"
        :map-default-z="mapConfig?.default_z ?? 1"
        :checkmk-url="checkmkUrl"
        :avoid="selectedObjectAnchor"
        :save-error="propsRefusal?.text ?? null"
        :filter-refusal="propsRefusal?.atFilter ?? null"
        @close="onPropsModalClose"
        @save="onPropsModalSave"
        @delete="onPropsModalDelete"
        @detach="onPropsModalDetach"
      />
    </Teleport>

    <MapSettingsModal
      v-if="showSettings && mapConfigAsRead"
      :map="mapConfigAsRead"
      :geo-map-view="settingsGeoMapView"
      :parent-map-size="settingsParentMapSize"
      :initial-focus="settingsFocus"
      @close="showSettings = false"
      @updated="onSettingsUpdated"
      @pick-geo-map-view="onSettingsPickGeoMapView"
      @geo-map-view-change="onSettingsGeoMapViewChange"
    />
  </div>
</template>

<style scoped>
.maps-map-view {
  display: flex;
  flex: 1 1 0%;
  flex-direction: column;
  overflow: hidden;
  background: var(--ux-theme-1);

  /* The map's own design values, declared here so everything below inherits
     one set. Only values Checkmk has no token for live here — a map does not
     get its own idea of a radius, a font size or a state colour. */

  /* The surface of controls floating over a map. Checkmk's tooltip surface
     rather than the map's own, so a card stands off the map. */
  --maps-map-view-overlay-bg: var(--default-tooltip-background-color);

  /* Keeps an icon legible on any backdrop in either theme, where the
     theme-coupled invert it replaces left dark-map icons invisible in the
     light theme and wrongly inverted coloured logos. */
  --maps-map-view-icon-halo: drop-shadow(0 0 1.5px rgb(0 0 0 / 60%))
    drop-shadow(0 0 1.5px rgb(255 255 255 / 90%));

  /* The unfilled remainder of a gauge, and of a utilisation ring. A neutral
     grey rather than a theme surface, because it has to read on a light and a
     dark map background alike. */
  --maps-map-view-gauge-track: color-mix(in srgb, var(--interactive-neutral) 50%, transparent);

  /* Label plates: light text on a dark plate whatever the theme, since the
     plate sits on the operator's own background image. */
  --maps-map-view-label-bg: rgb(0 0 0 / 65%);
  --maps-map-view-label-ink: var(--white);
  --maps-map-view-text-halo: 0 1px 3px rgb(0 0 0 / 90%);

  /* An object whose image the site does not have. */
  --maps-map-view-missing-ink: var(--status-color-missing);
  --maps-map-view-missing-bg: color-mix(in srgb, var(--color-state-warning) 25%, transparent);

  /* An object monitoring does not know: a dimmed disc behind its dashed edge. */
  --maps-map-view-missing-fill: color-mix(in srgb, var(--interactive-neutral) 40%, transparent);
  --maps-map-view-grid: color-mix(in srgb, var(--interactive-accent) 60%, transparent);

  /* Gadgets keep a dark "instrument" look in either theme: their value text is
     always light, and the label halo keeps it legible on a light map
     background, with a neutral track above. */
  --maps-map-view-gadget-bg: rgb(0 0 0 / 55%);
  --maps-map-view-gadget-bar-bg: rgb(0 0 0 / 50%);
  --maps-map-view-gadget-ring: rgb(255 255 255 / 15%);
  --maps-map-view-gadget-ink: var(--white);
  --maps-map-view-gadget-ink-dim: rgb(255 255 255 / 80%);
}

.maps-map-view__shell {
  position: relative;
  display: flex;
  flex: 1 1 0%;
  overflow: hidden;
}

.maps-map-view__kiosk-corner {
  position: fixed;
  top: var(--dimension-5);
  right: var(--dimension-5);
  z-index: 7;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: var(--dimension-4);

  /* As wide as the pill, it would take the clicks meant for the map's toolbar. */
  pointer-events: none;
}

.maps-map-view__kiosk-corner > * {
  pointer-events: auto;
}

.maps-map-view__state-alert {
  position: absolute;
  bottom: var(--dimension-6);
  left: 50%;
  z-index: 7;
  max-width: calc(100% - 2 * var(--dimension-6));
  transform: translateX(-50%);
  pointer-events: none;
}

.maps-map-view__save-conflict {
  position: absolute;
  top: var(--dimension-6);
  left: 50%;
  z-index: 7;
  max-width: calc(100% - 2 * var(--dimension-6));
  transform: translateX(-50%);
}

.maps-map-view__loading {
  position: absolute;
  inset: 0;
  z-index: 30;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--dimension-5);
  font-size: var(--font-size-normal);
  line-height: 16px;
  color: var(--font-color-dimmed);
  background: var(--ux-theme-1);
}

.maps-map-view__bar-enter-from,
.maps-map-view__bar-leave-to {
  opacity: 0;
  transform: translateY(4px) scale(0.95);
}

.maps-map-view__bar-enter-active {
  transition:
    opacity 0.15s cubic-bezier(0, 0, 0.2, 1),
    transform 0.15s cubic-bezier(0, 0, 0.2, 1);
}

.maps-map-view__bar-leave-active {
  transition:
    opacity 0.1s cubic-bezier(0.4, 0, 1, 1),
    transform 0.1s cubic-bezier(0.4, 0, 1, 1);
}
</style>
