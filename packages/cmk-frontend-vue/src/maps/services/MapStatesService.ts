/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { paths } from 'cmk-shared-typing/typescript/maps_openapi'
import { CmkApiError } from 'cmk-ui-library/lib/error'
import type { FastApiEvent } from 'cmk-ui-library/lib/fastapi-client/client'
import usei18n from 'cmk-ui-library/lib/i18n'
import { type EventStream, createEventStream } from 'cmk-ui-library/lib/sse/eventStream'
import {
  type Ref,
  type ShallowRef,
  computed,
  markRaw,
  ref,
  shallowRef,
  triggerRef,
  watch
} from 'vue'

import type { ConnectionsApi } from '@/maps/api/connections'
import type { SignedBytes } from '@/maps/api/mapConfig'
import type { MapStatesApi, RadarOverride, ViewPreview } from '@/maps/api/mapStates'
import type { MonitoringObjectsApi } from '@/maps/api/monitoringObjects'
import { isGridMemberId } from '@/maps/api/wire'
import type { MapService } from '@/maps/services/MapService'
import type { MapsAuthService } from '@/maps/services/MapsAuthService'
import type {
  AggregationNode,
  DaemonRuntime,
  FolderTreeDelta,
  FolderTreeNode,
  FolderTreeOverride,
  MapConfig,
  MapElement,
  MapStates,
  MetricPoint,
  MonitoringState,
  ObjectState,
  TopologyDelta,
  TopologyNode,
  TopologyTiming
} from '@/maps/types/api'
import { resolveStreamUrl } from '@/maps/utils/deploymentBase'
import { mapOwnerKind } from '@/maps/utils/mapVisibility'
import { getEffectiveObjectType } from '@/maps/utils/naming'
import { parsePerfData } from '@/maps/utils/perf'
import { isProblemState } from '@/maps/utils/problemState'
import { stateRank } from '@/maps/utils/stateColors'
import { claimStreamTab } from '@/maps/utils/streamTab'

type MapEvent = FastApiEvent<paths, '/api/v1/sse/maps/{name}'>
type MapSavedListener = (mapName: string, sig: string) => void
type MapEventData<Name extends MapEvent['event']> = Extract<MapEvent, { event: Name }>['data']

// Depth the detail drawer needs for the full leaf list even when the icon is
// collapsed on the canvas.
const AGG_DRAWER_DEPTH = 10
// The global "State refresh interval" until the daemon has told it.
const STATE_REFRESH_FALLBACK_S = 5

const HISTORY_MAX = 10080 // up to 7d at 1min resolution

const NOTIFICATIONS_STORAGE_KEY = 'maps_notifications'

// Fire a browser notification when `name` worsens into a bad state. Shared by
// the flat-states path and the foldertree snapshot diff so the policy lives once.
function maybeNotify(name: string, state: string, prevState: string | undefined) {
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted') {
    return
  }
  if (stateRank(state) <= stateRank(prevState ?? 'OK') || !isProblemState(state)) {
    return
  }
  new Notification(`Maps: ${state}`, { body: name, tag: name })
}

// A generated object's id says nothing to the operator; what it stands for does.
function notificationName(obj: ObjectState): string {
  if (!obj.host_name) {
    return obj.object_id
  }
  return obj.service_description ? `${obj.host_name} / ${obj.service_description}` : obj.host_name
}

/**
 * Whether the metrics of ``obj`` are kept over time, for a graph on the map to
 * draw. Not a grid's members, which no graph shows: a grid holds up to a
 * thousand, whose histories would fill the tab on a wall display.
 */
function recordsHistory(obj: ObjectState): obj is ObjectState & { perf_data: string } {
  return Boolean(obj.perf_data) && !isGridMemberId(obj.object_id)
}

function notifyStateChange(obj: ObjectState, prev: ObjectState | undefined) {
  // A grid's members come and go with its filter: one that joins in trouble is
  // no change of state, and a grid of hundreds would raise as many.
  if (!prev && isGridMemberId(obj.object_id)) {
    return
  }
  maybeNotify(notificationName(obj), obj.state, prev?.state)
}

function collectFolderHostStates(node: FolderTreeNode, out: Map<string, string>) {
  if (node.kind === 'host') {
    out.set(node.title, node.state)
    return
  }
  for (const c of node.children) {
    collectFolderHostStates(c, out)
  }
}

// Index every node by its (unique) path so folder-tree deltas can patch in place.
function indexFolderTree(node: FolderTreeNode, out: Map<string, FolderTreeNode>) {
  out.set(node.path, node)
  for (const c of node.children) {
    indexFolderTree(c, out)
  }
}

// Foldertree maps ship no flat states list, so host-state notifications are
// derived by diffing successive tree snapshots. Returns the new snapshot to
// store; a null `prev` only primes (else every bad host would alert on load).
function diffNotifyFolderTree(
  tree: FolderTreeNode | null,
  prev: Map<string, string> | null
): Map<string, string> | null {
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted' || !tree) {
    return null
  }
  const current = new Map<string, string>()
  collectFolderHostStates(tree, current)
  if (prev !== null) {
    for (const [host, state] of current) {
      maybeNotify(host, state, prev.get(host))
    }
  }
  return current
}

/** How often to test whether the stream has become reachable again. */
const STREAM_REPROBE_INTERVAL_MS = 60_000
/**
 * How long a hidden tab keeps its stream. An open stream holds one of the few
 * connections a browser allows per host and a site Apache worker, so a tab left
 * in the background gives both back. The delay only spares a glance at another
 * tab the reconnect; the daemon sends a full state to every stream that joins.
 */
const HIDDEN_STREAM_GRACE_MS = 5_000

/**
 * What the map's states are worth: none yet, current, the last known ones, or
 * none ever, the connection having failed before any arrived.
 */
export type LiveStatus = 'connecting' | 'live' | 'lost' | 'unreachable'

/**
 * The live state of the open map.
 *
 * The daemon pushes state and topology over one event stream and the service
 * applies it: full ticks replace, deltas patch. The connection itself — opening,
 * reconnecting, and falling back to polling behind a proxy that will not pass
 * ``text/event-stream`` — belongs to the shared stream client, so what is left
 * here is only what the frames mean.
 *
 * BI aggregations are the exception: they are resolved GUI-side and refreshed on
 * their own interval, because they depend on hosts and services that need not be
 * on the map, so no tick of the map's own stream would reflect their change.
 */
export class MapStatesService {
  public readonly states: Ref<Record<string, ObjectState>> = ref({})
  public readonly metricValues: Ref<Record<string, Record<string, MetricPoint[]>>> = ref({})
  public readonly metricTitles: Ref<Record<string, Record<string, string>>> = ref({})
  public readonly connected: Ref<boolean> = ref(false)
  /**
   * Distributed monitoring: federation sites that stopped answering. Foldertree
   * leaves from these sites freeze on their last known state.
   */
  public readonly deadSites: Ref<string[]> = ref([])
  public readonly lastUpdate: Ref<number | null> = ref(null)
  public readonly initialLoad: Ref<boolean> = ref(false)
  /**
   * Why state could not be read, null while it can be. A map whose content *is*
   * the snapshot -- a radar map -- has nothing to fall back on and would
   * otherwise sit on a spinner that never stops, so it shows this instead.
   */
  public readonly loadError: Ref<string | null> = ref(null)
  // A snapshot taken without the monitoring core holds no state worth keeping.
  private readonly hadLiveStates = ref(false)
  public readonly liveStatus = computed((): LiveStatus => {
    if (this.connected.value) {
      return 'live'
    }
    if (this.hadLiveStates.value) {
      return 'lost'
    }
    return this.lastUpdate.value === null && !this.loadError.value ? 'connecting' : 'unreachable'
  })
  /**
   * Counts the refreshes after a command, for what is fetched beside the
   * stream -- an object's comments and downtimes -- to follow along.
   */
  public readonly commandRefreshes: Ref<number> = ref(0)
  public readonly topology: Ref<TopologyNode[]> = ref([])
  public readonly topologyReady: Ref<boolean> = ref(false)
  /**
   * Bumped on every applied topology timing patch. A consumer reading a node's
   * timing off a captured reference (the flow map's drawer) watches this to
   * re-derive; the in-place field write alone does not always trigger it.
   */
  public readonly topologyTimingVersion: Ref<number> = ref(0)
  /**
   * The resolved tree of a foldertree map, null for every other type.
   *
   * Not deep-reactive: at 100k+ nodes that alone costs more than the render. A
   * full tick replaces it wholesale, a delta patches nodes in place through the
   * path index and notifies with ``triggerRef``.
   */
  public readonly folderTree: ShallowRef<FolderTreeNode | null> = shallowRef(null)
  /**
   * Nodes patched in place are invisible to Vue, and ``triggerRef`` is swallowed
   * by a ``computed`` that returns the same reference. Consumers read this
   * counter to re-derive.
   */
  public readonly folderTreeVersion: Ref<number> = ref(0)
  /** False once the stream turned out to be unreachable and polling took over. */
  public readonly streamAvailable: Ref<boolean> = ref(true)
  public readonly notificationsEnabled: Ref<boolean> = ref(
    typeof Notification !== 'undefined' &&
      Notification.permission === 'granted' &&
      localStorage.getItem(NOTIFICATIONS_STORAGE_KEY) === '1'
  )
  /**
   * A radar filter the settings preview is editing. While set, the next fetch
   * carries it instead of the stored one.
   */
  public readonly radarOverride: Ref<RadarOverride | null> = ref(null)
  /**
   * The same for a foldertree's server-side view fields. While set, stream deltas
   * are ignored, because they are built from the stored config and would clobber
   * the preview.
   */
  public readonly folderOverride: Ref<FolderTreeOverride | null> = ref(null)
  /** Counts the hand-overs of the open map, so a client without the stream asks again. */
  public readonly handedOver: Ref<number> = ref(0)
  /** The knobs the daemon is running on, as it reported them with the last tick. */
  public readonly runtime: Ref<DaemonRuntime | null> = ref(null)

  private stream: EventStream | null = null
  private currentMap: string | null = null
  /**
   * The connect in flight. The "already open" guard below only catches a
   * reconnect once the stream is up; this catches an overlapping connect before
   * that (a view effect firing twice on mount), which otherwise tore down and
   * re-registered on every load. The overlapping caller gets the same promise,
   * so it too only continues once the map is registered.
   */
  private connecting: { map: string; done: Promise<void> } | null = null
  /**
   * How the open map was last handed to the daemon, to hand it over again. The
   * daemon keeps registrations in memory only, so after a restart it no longer
   * knows the map; and a site start rotates the secret that every signed config
   * is checked against.
   */
  private registration: (() => Promise<MapStates>) | null = null
  private handOverSeq = 0
  /**
   * Only the latest answer that replaces the states is shown: a preview
   * refreshes per edit, and a hand-over answers with states of its own.
   */
  private statesSeq = 0
  /** The fetch a stream tick started for the settings preview, while it runs. */
  private previewTick: Promise<void> | null = null
  private savedRegistrations: Promise<void> = Promise.resolve()
  /** The map shown as stored once the daemon held a later version, until it takes one again. */
  private reloadedAsOlder: string | null = null
  private readonly mapSavedListeners = new Set<MapSavedListener>()
  // Lets a stream take over the slot of this tab's probe or reloaded page.
  private readonly tab = claimStreamTab()
  private connectRun = 0
  private folderTreeIndex = new Map<string, FolderTreeNode>()
  /** Previous foldertree host states, for deriving notifications. */
  private prevFolderHostStates: Map<string, string> | null = null
  private aggTimer: ReturnType<typeof setTimeout> | null = null
  private postCommandTimer: ReturnType<typeof setTimeout> | null = null
  /** The aggregations being resolved, as `aggregationsKey` names them. */
  private aggInFlight: string | null = null
  private hiddenTimer: ReturnType<typeof setTimeout> | null = null
  /** True while the tab is hidden and the stream and aggregation poll are closed. */
  private paused = false

  public constructor(
    private readonly api: Pick<
      MapStatesApi,
      'register' | 'registerEdit' | 'registerSavedOnly' | 'fetchStates'
    >,
    private readonly connectionsApi: Pick<ConnectionsApi, 'fetchMetricHistory'>,
    private readonly objectsApi: Pick<
      MonitoringObjectsApi,
      'fetchAggregationStates' | 'fetchAggregationTree'
    >,
    private readonly auth: Pick<MapsAuthService, 'refresh' | 'user'>,
    private readonly maps: Pick<
      MapService,
      'currentMap' | 'currentMapAccess' | 'getSignedMap' | 'showStored'
    >
  ) {
    watch(
      this.connected,
      (connected) => {
        this.hadLiveStates.value ||= connected
      },
      { flush: 'sync' }
    )
    // Whichever way the map's aggregations change: the map reaching the store
    // after its registration, an edit, another view's save. The first
    // registration of a map resolves them itself.
    watch(
      () => aggregationsKey(this.maps.currentMap.value),
      () => {
        if (this.maps.currentMap.value?.name === this.currentMap && !this.initialLoad.value) {
          void this.refreshAggregations()
        }
      }
    )
  }

  public getState(objectId: string): ObjectState | undefined {
    return this.states.value[objectId]
  }

  /**
   * Binds to a map: hands the daemon the signed config, loads the first states
   * and opens the stream.
   */
  public connectToMap(mapName: string, signed?: SignedBytes): Promise<void> {
    if (this.connecting?.map === mapName) {
      return this.connecting.done
    }
    if (this.currentMap === mapName && this.stream) {
      return Promise.resolve()
    }
    const done = this.connect(mapName, signed).finally(() => {
      if (this.connecting?.done === done) {
        this.connecting = null
      }
    })
    this.connecting = { map: mapName, done }
    return done
  }

  private async connect(mapName: string, signed?: SignedBytes): Promise<void> {
    const { _t } = usei18n()
    this.disconnect()
    // A later connect or disconnect owns the timer, the stream and the errors.
    const run = this.connectRun
    const superseded = () => run !== this.connectRun
    try {
      this.currentMap = mapName
      this.initialLoad.value = true
      try {
        if (signed) {
          // Signed afresh for a later hand-over: the key may have rotated by then.
          await this.handOver(
            mapName,
            () => this.api.register(mapName, signed, this.viewPreview()),
            this.signedRegistration(mapName)
          )
        } else {
          await this.refresh()
        }
        if (superseded()) {
          return
        }
        // Resolve aggregations now that the map's objects are loaded, then keep
        // them live on their own interval.
        void this.refreshAggregations()
        this.startAggregationTimer()
      } finally {
        if (!superseded()) {
          this.initialLoad.value = false
        }
      }
      await this.openStream(mapName)
    } catch (e: unknown) {
      if (superseded()) {
        throw e
      }
      // Also for a daemon that never answered: the caller reports it, but a map
      // that got no states needs the reason on screen, not only in a toast.
      this.loadError.value = e instanceof Error ? e.message : _t('Live connection failed')
      throw e
    }
  }

  /**
   * Re-pushes a locally edited config and shows the states it answers with.
   *
   * The daemon caches the map it was handed at connect time, so an edit that
   * changes the resolvable object set would otherwise show no state until a full
   * reload.
   */
  public async reregister(map: MapConfig): Promise<void> {
    if (!this.currentMap || map.name !== this.currentMap) {
      return
    }
    // The daemon takes unsaved edits of the user's own maps only; another
    // user's map shows its edits once they are saved.
    if (!this.ownsCurrentMap()) {
      return
    }
    await this.handOver(this.currentMap, () => this.api.registerEdit(map, this.viewPreview()))
  }

  /**
   * Hands the daemon the open map as it was just saved, which tells every other
   * view of it to show the saved version. ``restored`` is the stored version
   * shown again after a save was refused, which no other view needs to hear of.
   */
  public registerSaved(
    mapName: string,
    signed: SignedBytes,
    { restored = false }: { restored?: boolean } = {}
  ): Promise<void> {
    // One after the other, so the daemon ends up with the version saved last.
    const registered = this.savedRegistrations.then(async () => {
      if (this.currentMap !== mapName) {
        // Saved on the way out: the views still open need to hear of it.
        return this.api.registerSavedOnly(mapName, signed)
      }
      if (restored) {
        return this.handOver(
          mapName,
          () => this.api.register(mapName, signed, this.viewPreview()),
          this.signedRegistration(mapName)
        )
      }
      if (this.ownsCurrentMap()) {
        // The daemon resolved the edits as they were made, so the states are known.
        this.registration = this.signedRegistration(mapName)
        try {
          await this.api.registerSavedOnly(mapName, signed)
        } catch (e: unknown) {
          // A daemon that lost the map gets it again from the next fetch.
          if (!isDaemonBusy(e) && !this.showStoredOnRefusal(mapName, e)) {
            throw e
          }
        }
        return
      }
      return this.handOver(
        mapName,
        () => this.api.register(mapName, signed, this.viewPreview(), { saved: true }),
        this.signedRegistration(mapName)
      )
    })
    this.savedRegistrations = registered.catch(() => undefined)
    return registered
  }

  /** Called with the version of the open map the stream says is saved. */
  public onMapSaved(listener: MapSavedListener): () => void {
    this.mapSavedListeners.add(listener)
    return () => this.mapSavedListeners.delete(listener)
  }

  private ownsCurrentMap(): boolean {
    const access = this.maps.currentMapAccess.value
    return !!access && mapOwnerKind(access, this.auth.user.value?.user_id) === 'you'
  }

  private signedRegistration(
    mapName: string,
    options: { saved?: boolean } = {}
  ): () => Promise<MapStates> {
    return async () =>
      this.api.register(mapName, await this.maps.getSignedMap(mapName), this.viewPreview(), options)
  }

  private viewPreview(): ViewPreview {
    return { radar: this.radarOverride.value, folder: this.folderOverride.value }
  }

  /**
   * Hands the map to the daemon and shows the states it answers with.
   * ``later`` is what hands it over again to a daemon that lost it.
   */
  private async handOver(
    mapName: string,
    registration: () => Promise<MapStates>,
    later: () => Promise<MapStates> = registration
  ): Promise<void> {
    this.registration = later
    const handOver = ++this.handOverSeq
    const answer = ++this.statesSeq
    let registered: MapStates | null = null
    try {
      registered = await registration()
      this.reloadedAsOlder = null
    } catch (e: unknown) {
      // Registered or not, a daemon that is busy or failed the states is asked
      // for them as before; the fetch hands the map over again if it has to.
      // One holding a later version shows the states of that one meanwhile.
      if (!isDaemonBusy(e) && !this.showStoredOnRefusal(mapName, e)) {
        throw e
      }
    }
    // A later hand-over, or another map, answers for the map now.
    if (handOver !== this.handOverSeq || this.currentMap !== mapName) {
      return
    }
    this.handedOver.value++
    if (registered) {
      // A refresh started meanwhile answers for a later edit.
      if (answer === this.statesSeq) {
        this.applyStates(registered)
      }
    } else {
      await this.refresh()
    }
  }

  /**
   * The daemon holds a later version of the map than the one handed over: shows
   * the stored one, which registers it. Once only, so a stored version the
   * daemon still refuses is reported rather than loaded again and again.
   */
  private showStoredOnRefusal(mapName: string, e: unknown): boolean {
    if (!holdsLaterVersion(e) || this.reloadedAsOlder === mapName) {
      return false
    }
    this.reloadedAsOlder = mapName
    void this.maps.showStored(mapName).catch(() => undefined)
    return true
  }

  public dispose(): void {
    this.disconnect()
  }

  public disconnect(): void {
    this.connectRun++
    // A connect that is let go of is no answer for the next one to the same map.
    this.connecting = null
    document.removeEventListener('visibilitychange', this.onVisibilityChange)
    this.clearHiddenTimer()
    this.paused = false
    this.stream?.disconnect()
    this.stream = null
    this.registration = null
    this.stopAggregationTimer()
    if (this.postCommandTimer) {
      clearTimeout(this.postCommandTimer)
      this.postCommandTimer = null
    }
    this.connected.value = false
    this.initialLoad.value = false
    this.loadError.value = null
    // What the last map's daemon said is not news about the next one.
    this.lastUpdate.value = null
    this.hadLiveStates.value = false
    this.deadSites.value = []
    this.states.value = {}
    this.metricValues.value = {}
    this.metricTitles.value = {}
    this.topology.value = []
    this.topologyReady.value = false
    this.folderTree.value = null
    this.folderTreeIndex = new Map()
    this.prevFolderHostStates = null
    this.folderOverride.value = null
    // Reset so the next map attempts the stream fresh instead of inheriting a
    // sticky fallback from a map that happened to be unreachable.
    this.streamAvailable.value = true
    this.currentMap = null
  }

  /** Refetches the map's states now. */
  public async refresh(): Promise<void> {
    const { _t } = usei18n()
    const mapAtStart = this.currentMap
    if (!mapAtStart) {
      return
    }
    const refresh = ++this.statesSeq
    try {
      const data = await this.fetchStates(mapAtStart)
      if (this.currentMap === mapAtStart && refresh === this.statesSeq) {
        this.applyStates(data)
      }
    } catch (e: unknown) {
      if (this.currentMap !== mapAtStart || refresh !== this.statesSeq) {
        return
      }
      this.connected.value = false
      this.loadError.value = e instanceof Error ? e.message : _t('Failed to load states')
    }
  }

  private applyStates(data: MapStates): void {
    const newStates: Record<string, ObjectState> = {}
    const ts = Date.now() / 1000
    for (const s of data.states) {
      if (this.notificationsEnabled.value) {
        notifyStateChange(s, this.states.value[s.object_id])
      }
      newStates[s.object_id] = s
      if (recordsHistory(s)) {
        this.recordMetricValues(s.object_id, s.perf_data, ts)
      }
    }
    for (const id of Object.keys(this.states.value)) {
      // Aggregation entries are owned by the aggregation poll, not by the
      // daemon, so they are never in `newStates` and must not be dropped.
      if (!newStates[id] && this.states.value[id]?.type !== 'aggregation') {
        delete this.states.value[id]
      }
    }
    Object.assign(this.states.value, newStates)
    this.lastUpdate.value = ts
    this.connected.value = data.connection_ok
    this.deadSites.value = data.dead_sites
    this.runtime.value = data.runtime
    this.setFolderTree(data.folder_tree ?? null)
    if (this.notificationsEnabled.value) {
      this.prevFolderHostStates = diffNotifyFolderTree(
        this.folderTree.value,
        this.prevFolderHostStates
      )
    }
    this.loadError.value = null
  }

  /**
   * The map's states, handing the map over again to a daemon that lost it (404).
   */
  private async fetchStates(mapName: string): Promise<MapStates> {
    const fetch = () => this.api.fetchStates(mapName, this.viewPreview())
    // Taken now: by the time the error arrives, another map may have been opened.
    const registration = this.registration
    try {
      return await fetch()
    } catch (e: unknown) {
      if (e instanceof CmkApiError && e.statusCode === 401) {
        // The session ended elsewhere: the auth service sends the SPA to the login.
        await this.auth.refresh()
        throw e
      }
      if (!registration || !(e instanceof CmkApiError && e.statusCode === 404)) {
        throw e
      }
      // Another map, or a newer config of this one, was handed over meanwhile.
      const superseded = () => this.registration !== registration
      const states = await registration()
      if (superseded()) {
        throw e
      }
      this.restartStream()
      return states
    }
  }

  /**
   * The stream fell back to polling while the restarted daemon did not know the
   * map: reopen it now rather than at the next re-probe.
   */
  private restartStream(): void {
    if (!this.paused && this.stream?.isPolling()) {
      this.reopenStream()
    }
  }

  /**
   * A fresh connect tries the stream first even if it had fallen back to
   * polling; a stream that still cannot open reports the fallback again.
   */
  private reopenStream(): void {
    this.stream?.disconnect()
    this.streamAvailable.value = true
    void this.stream?.connect()
  }

  /**
   * Re-registers the saved map, signed, after its settings were saved.
   *
   * Unlike an editor preview this works for an admin who saved someone else's
   * map: the daemon takes unsigned config only for the caller's own maps.
   */
  public async reregisterSavedWithIndicator(): Promise<void> {
    const mapName = this.currentMap
    if (!mapName) {
      return
    }
    this.initialLoad.value = true
    try {
      await this.handOver(
        mapName,
        this.signedRegistration(mapName, { saved: true }),
        this.signedRegistration(mapName)
      )
      void this.refreshAggregations()
    } finally {
      this.initialLoad.value = false
    }
  }

  /**
   * Refetches after a command. Twice, because the monitoring core applies a
   * command asynchronously and the first read can still show the old state.
   */
  public refreshAfterCommand(): void {
    void this.refresh()
    this.commandRefreshes.value++
    if (this.postCommandTimer) {
      clearTimeout(this.postCommandTimer)
    }
    this.postCommandTimer = setTimeout(() => {
      this.postCommandTimer = null
      void this.refresh()
      this.commandRefreshes.value++
    }, 1500)
  }

  public setRadarOverride(filter: string | null, filterValue?: string, objectFilter = ''): void {
    this.radarOverride.value =
      filter && typeof filterValue === 'string' ? { filter, filterValue, objectFilter } : null
    void this.refresh()
  }

  /**
   * Refetches only when a server-side field actually changed: the client-side
   * toggles re-post the whole patch, and a full tree rebuild costs seconds on a
   * site with 100k hosts.
   */
  public setFolderTreeOverride(override: FolderTreeOverride | null): void {
    if (JSON.stringify(override) === JSON.stringify(this.folderOverride.value)) {
      return
    }
    this.folderOverride.value = override
    void this.refresh()
  }

  public async toggleNotifications(): Promise<void> {
    if (typeof Notification === 'undefined') {
      return
    }
    if (this.notificationsEnabled.value) {
      this.notificationsEnabled.value = false
      localStorage.setItem(NOTIFICATIONS_STORAGE_KEY, '0')
      return
    }
    if (Notification.permission === 'denied') {
      return
    }
    if (Notification.permission !== 'granted') {
      const result = await Notification.requestPermission()
      if (result !== 'granted') {
        return
      }
    }
    this.notificationsEnabled.value = true
    localStorage.setItem(NOTIFICATIONS_STORAGE_KEY, '1')
  }

  /** Seeds an object's metric history from the backend, for a chart opened cold. */
  public async prefillMetricHistory(
    objectId: string,
    connectionId: string,
    host: string,
    service: string | null,
    timeWindowMinutes: number
  ): Promise<void> {
    try {
      const data = await this.connectionsApi.fetchMetricHistory(
        connectionId,
        host,
        service,
        timeWindowMinutes
      )
      if (!Object.keys(data.series).length) {
        return
      }
      if (Object.keys(data.titles).length) {
        this.metricTitles.value[objectId] = { ...data.titles }
      }
      const values: Record<string, MetricPoint[]> = { ...(this.metricValues.value[objectId] ?? {}) }
      for (const [label, points] of Object.entries(data.series)) {
        const existing = values[label] ?? []
        const existingTs = new Set(existing.map((p) => p.ts))
        values[label] = [...points.filter((p) => !existingTs.has(p.ts)), ...existing]
          .sort((a, b) => a.ts - b.ts)
          .slice(-HISTORY_MAX)
      }
      this.metricValues.value[objectId] = values
    } catch {
      // A backend without metric history (plain Nagios) is not an error here.
    }
  }

  public clearMetricValues(objectId: string): void {
    this.metricValues.value[objectId] = {}
  }

  private async openStream(mapName: string): Promise<void> {
    this.stream = createEventStream<MapEvent>({
      url: () => resolveStreamUrl(mapName, this.tab.name),
      handlers: {
        state_update: (msg) => this.applyStateUpdate(msg),
        topology_update: (msg) => this.applyTopologyUpdate(msg),
        map_saved: (msg) => {
          for (const listener of this.mapSavedListeners) {
            listener(msg.map, msg.sig)
          }
        },
        stream_taken: () => {
          this.tab.rename()
          void this.stream?.reconnect()
        }
      },
      poll: {
        fetch: () => this.refresh(),
        intervalMs: this.stateRefreshMs(),
        reprobeIntervalMs: STREAM_REPROBE_INTERVAL_MS
      },
      onFallback: () => {
        this.streamAvailable.value = false
        // An event stream cannot tell a refused credential from a proxy that
        // blocks it; the states request can, and recovers from the former.
        void this.refresh()
      },
      onRecovered: () => {
        this.streamAvailable.value = true
      }
    })
    document.addEventListener('visibilitychange', this.onVisibilityChange)
    // A map opened in a background tab has its first states from the fetch and
    // opens the stream only once it is looked at.
    if (document.hidden) {
      this.pause()
      return
    }
    await this.stream.connect()
  }

  private readonly onVisibilityChange = (): void => {
    if (document.hidden) {
      this.schedulePause()
      return
    }
    this.clearHiddenTimer()
    if (this.paused) {
      this.resume()
    }
  }

  private schedulePause(): void {
    if (this.hiddenTimer || this.paused) {
      return
    }
    this.hiddenTimer = setTimeout(() => {
      this.hiddenTimer = null
      this.pause()
    }, HIDDEN_STREAM_GRACE_MS)
  }

  private clearHiddenTimer(): void {
    if (this.hiddenTimer) {
      clearTimeout(this.hiddenTimer)
      this.hiddenTimer = null
    }
  }

  private pause(): void {
    this.paused = true
    this.stream?.disconnect()
    this.stopAggregationTimer()
  }

  private resume(): void {
    this.paused = false
    this.reopenStream()
    void this.refreshAggregations()
    this.startAggregationTimer()
  }

  private applyTopologyUpdate(msg: MapEventData<'topology_update'>): void {
    this.applyTopologyDelta(msg.delta)
    this.topologyReady.value = true
    this.lastUpdate.value = msg.delta.generated_at
  }

  private applyStateUpdate(msg: MapEventData<'state_update'>): void {
    // The stream sends the states of the stored radar, not of the filter the
    // settings preview is editing: each tick asks for the preview's instead.
    if (this.radarOverride.value) {
      // Only an edit supersedes a running fetch: superseded by every tick, a
      // fetch slower than the interval would never be shown.
      this.previewTick ??= this.refresh().finally(() => {
        this.previewTick = null
      })
      return
    }
    for (const s of msg.states.states) {
      if (this.notificationsEnabled.value) {
        notifyStateChange(s, this.states.value[s.object_id])
      }
      this.states.value[s.object_id] = s
      if (recordsHistory(s)) {
        this.recordMetricValues(s.object_id, s.perf_data, msg.states.generated_at)
      }
    }
    if (msg.full) {
      const incoming = new Set(msg.states.states.map((s) => s.object_id))
      for (const id of Object.keys(this.states.value)) {
        // Keep the GUI-resolved aggregation entries across a full resend.
        if (!incoming.has(id) && this.states.value[id]?.type !== 'aggregation') {
          delete this.states.value[id]
        }
      }
    } else {
      for (const id of msg.removed_ids) {
        delete this.states.value[id]
      }
    }
    // Keeps next-check and overdue live without resending full state per recheck.
    for (const tm of msg.timing) {
      const existing = this.states.value[tm.object_id]
      if (existing) {
        existing.last_check = tm.last_check ?? null
        existing.next_check = tm.next_check ?? null
        existing.current_attempt = tm.current_attempt
      }
    }
    this.lastUpdate.value = msg.states.generated_at
    this.connected.value = msg.states.connection_ok
    this.deadSites.value = msg.states.dead_sites
    this.runtime.value = msg.states.runtime
    // A delta built from the stored config would overwrite a preview override.
    if (!this.folderOverride.value) {
      this.applyFolderTreeDelta(msg.states.folder_tree_delta)
    }
    if (this.notificationsEnabled.value) {
      this.prevFolderHostStates = diffNotifyFolderTree(
        this.folderTree.value,
        this.prevFolderHostStates
      )
    }
  }

  /** Replaces the whole tree (first load or a full tick) and rebuilds the index. */
  private setFolderTree(tree: FolderTreeNode | null): void {
    this.folderTree.value = tree ? markRaw(tree) : null
    this.folderTreeIndex = new Map()
    if (tree) {
      indexFolderTree(tree, this.folderTreeIndex)
    }
    this.folderTreeVersion.value++
  }

  private applyFolderTreeDelta(delta: FolderTreeDelta | null | undefined): void {
    if (!delta) {
      return
    }
    if (delta.full) {
      this.setFolderTree(delta.tree ?? null)
      return
    }
    for (const patch of delta.changed) {
      const node = this.folderTreeIndex.get(patch.path)
      if (!node) {
        continue
      }
      node.title = patch.title
      node.site_id = patch.site_id ?? null
      node.state = patch.state
      node.is_empty = patch.is_empty
      node.host_count = patch.host_count
      node.problem_count = patch.problem_count
      node.severity_counts = patch.severity_counts
      node.output = patch.output
      node.acknowledged = patch.acknowledged
      node.in_downtime = patch.in_downtime
      node.is_flapping = patch.is_flapping
      node.stale = patch.stale
      node.last_state_change = patch.last_state_change ?? null
      node.services_summary = patch.services_summary ?? null
      node.own_state = patch.own_state ?? null
      if (patch.children_order) {
        const byPath = new Map(node.children.map((c) => [c.path, c]))
        node.children = patch.children_order
          .map((path) => byPath.get(path))
          .filter((c): c is FolderTreeNode => c !== undefined)
      }
    }
    triggerRef(this.folderTree)
    this.folderTreeVersion.value++
  }

  private applyTopologyDelta(delta: TopologyDelta): void {
    if (delta.full) {
      this.topology.value = [...delta.added]
      this.applyTopologyTiming(delta.timing)
      return
    }
    // Only rebuild the array — which makes the flow map re-derive its d3 nodes —
    // when the structure actually changed. A timing-only tick patches in place
    // below: no node rebuild, no force-simulation restart, just the open drawer
    // reading the new next-check.
    if (delta.removed.length || delta.changed.length || delta.added.length) {
      const removed = new Set(delta.removed)
      const updated = new Map(delta.changed.map((n) => [n.name, n] as const))
      this.topology.value = this.topology.value
        .filter((n) => !removed.has(n.name))
        .map((n) => updated.get(n.name) ?? n)
        .concat(delta.added)
    }
    this.applyTopologyTiming(delta.timing)
  }

  /**
   * Patches check timing onto existing topology nodes in place, which keeps a
   * consumer reading ``.next_check`` live without replacing the array.
   */
  private applyTopologyTiming(timing: TopologyTiming[]): void {
    if (!timing.length) {
      return
    }
    this.topologyTimingVersion.value++
    const byName = new Map(this.topology.value.map((n) => [n.name, n] as const))
    for (const tm of timing) {
      const node = byName.get(tm.name)
      if (!node) {
        continue
      }
      node.last_check = tm.last_check ?? null
      node.next_check = tm.next_check ?? null
      node.current_attempt = tm.current_attempt
      if (tm.services.length && node.services.length) {
        const byService = new Map(node.services.map((s) => [s.name, s] as const))
        for (const st of tm.services) {
          const service = byService.get(st.name)
          if (service) {
            service.last_check = st.last_check ?? null
            service.next_check = st.next_check ?? null
          }
        }
      }
    }
  }

  // Polling faster than the daemon fetches would only fetch the same states again.
  private stateRefreshMs(): number {
    return (this.runtime.value?.state_refresh_interval || STATE_REFRESH_FALLBACK_S) * 1000
  }

  // BI aggregations refresh on their own cadence: they depend on hosts/services
  // that may not be on the map (so no SSE tick reflects their change), and a
  // map of only aggregation objects gets no SSE traffic at all.
  private startAggregationTimer(): void {
    if (this.aggTimer) {
      return
    }
    // Planned anew each round, so a changed state refresh interval applies at once.
    this.aggTimer = setTimeout(() => {
      this.aggTimer = null
      void this.refreshAggregations()
      this.startAggregationTimer()
    }, this.stateRefreshMs())
  }

  private stopAggregationTimer(): void {
    if (this.aggTimer) {
      clearTimeout(this.aggTimer)
      this.aggTimer = null
    }
  }

  /**
   * Resolves the map's BI aggregation objects (and lines showing one) GUI-side
   * and merges them into the same state map, keyed by object id. This owns those
   * entries — the daemon does not stream them.
   */
  private async refreshAggregations(): Promise<void> {
    const map = this.maps.currentMap.value
    const key = aggregationsKey(map)
    if (!map || this.aggInFlight === key) {
      return
    }
    const aggObjects = aggregationObjects(map)
    if (!aggObjects.length) {
      return
    }
    this.aggInFlight = key
    try {
      const ids = [...new Set(aggObjects.map((o) => o.aggregation_id))]
      const raw = await this.objectsApi.fetchAggregationStates(ids)
      // An expanded icon renders its subtree on the canvas, so those (and only
      // those) also need the tree; the drawer fetches its own when it opens.
      const treeByAgg = new Map<string, AggregationNode | null>()
      await Promise.all(
        [
          ...new Set(
            aggObjects.filter((o) => (o.expand_depth ?? 0) > 0).map((o) => o.aggregation_id)
          )
        ].map(async (aggId) => {
          const { tree } = await this.objectsApi.fetchAggregationTree(aggId, AGG_DRAWER_DEPTH)
          treeByAgg.set(aggId, tree)
        })
      )
      // Another map is shown by now, or an edit changed its aggregations.
      if (aggregationsKey(this.maps.currentMap.value) !== key) {
        return
      }
      for (const o of aggObjects) {
        const state = raw[o.aggregation_id]
        this.states.value[o.id] = state
          ? aggregationState(o.id, {
              state: state.state,
              output: state.output,
              acknowledged: state.acknowledged,
              in_downtime: state.in_downtime,
              stale: false,
              tree: treeByAgg.get(o.aggregation_id) ?? null
            })
          : aggregationState(o.id, { state: 'PENDING', stale: true })
      }
    } catch {
      // Leave existing entries in place on a transient failure; the next tick
      // retries. The daemon stream's own health is tracked by `connected`.
    } finally {
      if (this.aggInFlight === key) {
        this.aggInFlight = null
      }
    }
  }

  private recordMetricValues(objectId: string, perfData: string, ts: number): void {
    const metrics = parsePerfData(perfData)
    if (metrics.length === 0) {
      return
    }
    const values = this.metricValues.value[objectId] ?? {}
    for (const m of metrics) {
      const series = values[m.label] ?? []
      series.push({ ts, value: m.value, unit: m.unit })
      values[m.label] = series.length > HISTORY_MAX ? series.slice(-HISTORY_MAX) : series
    }
    this.metricValues.value[objectId] = values
  }
}

function aggregationObjects(map: MapConfig): (MapElement & { aggregation_id: string })[] {
  return map.objects.filter(
    (o): o is MapElement & { aggregation_id: string } =>
      getEffectiveObjectType(o) === 'aggregation' &&
      typeof o.aggregation_id === 'string' &&
      o.aggregation_id.length > 0
  )
}

/** What resolving a map's aggregations asks for, the map's name included. */
function aggregationsKey(map: MapConfig | null): string {
  return map
    ? JSON.stringify([
        map.name,
        aggregationObjects(map).map((o) => [o.id, o.aggregation_id, (o.expand_depth ?? 0) > 0])
      ])
    : ''
}

/**
 * A state entry for a BI aggregation. Spelled out because these are built here
 * rather than received, and the daemon's model requires every field.
 */
function aggregationState(
  objectId: string,
  fields: Partial<ObjectState> & { state: MonitoringState }
): ObjectState {
  return {
    object_id: objectId,
    type: 'aggregation',
    output: '',
    perf_data: '',
    check_command: '',
    acknowledged: false,
    in_downtime: false,
    stale: false,
    notifications_enabled: true,
    active_checks_enabled: true,
    address: '',
    alias: '',
    state_type: '',
    current_attempt: 0,
    max_attempts: 0,
    ...fields
  }
}

/** A daemon holding a later version of the map than the one handed over. */
function holdsLaterVersion(e: unknown): boolean {
  return e instanceof CmkApiError && e.statusCode === 409
}

/** A daemon that is busy or failed, as opposed to one that refused the request. */
function isDaemonBusy(e: unknown): boolean {
  return e instanceof CmkApiError && (e.statusCode === 429 || e.statusCode >= 500)
}
